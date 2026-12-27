#include "WindowTask.h"
#include "WindowModel.h"
#include "WindowWeights.h"
#include "BackendWiFi.h"
#include <freertos/FreeRTOS.h>
#include <freertos/queue.h>
#include <freertos/task.h>
#include <esp_timer.h>
#include <esp_random.h>
#include <esp_heap_caps.h>
#include <math.h>
#include <stdio.h>
#include <string.h>
#include <sys/time.h>

typedef struct {
    float x[ECG_WINDOW];
    uint32_t epoch,seq;
    int64_t end_ms;
    int fixture;
} Frame;

static Frame buffers[2];
static QueueHandle_t pending,available;
static Frame *current;
static unsigned used,flat,prev_adc;
// static uint32_t epoch,seq,session,gaps,last_us;
static uint32_t epoch,seq,session,last_us;
static QueueHandle_t liveSamples;
static TaskHandle_t sampler;
static esp_timer_handle_t sampleTimer;
static bool inferenceEnabled;
static uint32_t progress, gaps, leads, rails, flats, nonfinite, buffersBusy, streamDrops;

static void readEcg(void *arg) {
    (void)arg;
    for (;;) {
        uint32_t ticks = ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
        ECGSample sample;
        if (!ECG_ReadTimed(&sample, ticks > 1)) continue;
        if (inferenceEnabled) WindowTask_Push(&sample);
        if (xQueueSend(liveSamples, &sample, 0) != pdTRUE) {
            __atomic_add_fetch(&streamDrops, 1, __ATOMIC_RELAXED);
        }
    }
}

static void sampleTick(void *arg) {
    (void)arg;
    xTaskNotifyGive(sampler);
}

bool WindowTask_StartAcquisition(bool enableInference) {
    inferenceEnabled = enableInference;
    liveSamples = xQueueCreate(160, sizeof(ECGSample));
    if (!liveSamples) return false;
    const esp_timer_create_args_t config = {
        .callback = sampleTick,
        .dispatch_method = ESP_TIMER_TASK,
        .name = "ecg-250hz",
        .skip_unhandled_events = true,
    };
    if (esp_timer_create(&config, &sampleTimer) == ESP_OK &&
        xTaskCreate(readEcg, "ecg-adc", 4096, NULL, 5, &sampler) == pdPASS &&
        esp_timer_start_periodic(sampleTimer, 1000000U / ECG_SAMPLE_RATE_HZ) == ESP_OK) {
        return true;
    }
    if (sampleTimer) esp_timer_delete(sampleTimer);
    if (sampler) vTaskDelete(sampler);
    vQueueDelete(liveSamples);
    liveSamples = NULL;
    return false;
}

bool WindowTask_TakeSample(ECGSample *sample) {
    return liveSamples && xQueueReceive(liveSamples, sample, 0) == pdTRUE;
}

void WindowTask_LogStatus(void) {
    static int64_t lastLog;
    const int64_t now = esp_timer_get_time();
    if (now - lastLog < 5000000) return;
    lastLog = now;
    printf("[AI] buffer=%lu/%u gaps=%lu leads=%lu rails=%lu flat=%lu invalid=%lu busy=%lu stream_drop=%lu\n",
        (unsigned long)__atomic_load_n(&progress, __ATOMIC_RELAXED), (unsigned)ECG_WINDOW,
        (unsigned long)__atomic_load_n(&gaps, __ATOMIC_RELAXED),
        (unsigned long)__atomic_load_n(&leads, __ATOMIC_RELAXED),
        (unsigned long)__atomic_load_n(&rails, __ATOMIC_RELAXED),
        (unsigned long)__atomic_load_n(&flats, __ATOMIC_RELAXED),
        (unsigned long)__atomic_load_n(&nonfinite, __ATOMIC_RELAXED),
        (unsigned long)__atomic_load_n(&buffersBusy, __ATOMIC_RELAXED),
        (unsigned long)__atomic_load_n(&streamDrops, __ATOMIC_RELAXED));
}
static int64_t now_ms(void) {
    struct timeval tv;
    gettimeofday(&tv,NULL);
    return (int64_t)tv.tv_sec*1000+tv.tv_usec/1000;
}
static void worker(void *arg) {
    (void)arg;
    ECGHistory hist={0};
    uint32_t previous=0;
    Frame *frame;
    for(;;){
        if(xQueueReceive(pending,&frame,portMAX_DELAY)!=pdTRUE) continue;
        if(previous!=frame->epoch || frame->fixture>=0) hist.count=0;
        previous=frame->epoch;
        ECGDecision result;
        int64_t start=esp_timer_get_time();
        int ok=ecg_infer(frame->x,&hist,&result);
        unsigned duration=(unsigned)(esp_timer_get_time()-start);
        if(ok){
            int i=frame->fixture;
            int matches=i<0 || (fabsf(result.af-ecg_reference[i][0])<.0002f &&
                               fabsf(result.ect-ecg_reference[i][1])<.0002f);
            int sent=BackendWiFi_SendWindow(session,frame->seq,frame->end_ms,
                    frame->x,&result,duration,i,matches);
            const char *labels[]={"Normal","AFib","Premature"};
            printf("[AI] #%lu %s R=%d AF=%.6f E=%.6f us=%u heap=%u stack=%u MQTT=%s %s\n",
                (unsigned long)frame->seq,labels[result.label],result.peaks,
                result.af,result.ect,duration,(unsigned)heap_caps_get_minimum_free_size(MALLOC_CAP_8BIT),
                (unsigned)uxTaskGetStackHighWaterMark(NULL),sent?"queued":"skipped",
                i<0?"LIVE":matches?"REPLAY PASS":"REPLAY FAIL");
        // } else printf("[AI] Invalid signal, history cleared\n");
        } else printf("[AI] #%lu signal rejected: flat or fewer than 4 R peaks, history cleared\n",
                      (unsigned long)frame->seq);
        xQueueSend(available,&frame,portMAX_DELAY);
    }
}
bool WindowTask_Begin(void) {
    session=esp_random();
    available=xQueueCreate(2,sizeof(Frame *));
    pending=xQueueCreate(2,sizeof(Frame *));
    if(!available || !pending) return false;
    for(int i=0;i<2;i++){
        Frame *frame=&buffers[i];
        xQueueSend(available,&frame,0);
    }
    return xTaskCreatePinnedToCore(worker,"ecg-ai",24576,NULL,1,NULL,0)==pdPASS;
}
static int acquire(void) {
    if(current || xQueueReceive(available,&current,0)==pdTRUE) return 1;
    epoch++; used=0; return 0;
}
static void finish(int fixture) {
    current->epoch=epoch;
    current->seq=++seq;
    current->end_ms=now_ms();
    current->fixture=fixture;
    if(xQueueSend(pending,&current,0)==pdTRUE) current=NULL;
    else epoch++;
    used=0;
}
void WindowTask_Push(const ECGSample *s) {
    // Never splice across filter resets, gaps, clipping or electrode loss.
    int gap=s->missedSample || (last_us && s->timestampUs-last_us>=8000U);
    last_us=s->timestampUs;
    flat=s->raw==prev_adc?flat+1:1; prev_adc=s->raw;
    const bool rail = s->raw == 0 || s->raw >= 4095;
    const bool invalid = !isfinite(s->filtered);
    // if(gap || s->leadsOff || s->raw==0 || s->raw>=4095 || flat>=250 || !isfinite(s->filtered)){
    if (gap || s->leadsOff || rail || flat >= 250 || invalid) {
        // if(gap) gaps++;
        // if(used || gap) printf("[AI] reset n=%u gaps=%lu off=%u raw=%u\n",
        //     used,(unsigned long)gaps,(unsigned)s->leadsOff,(unsigned)s->raw);
        if (gap) __atomic_add_fetch(&gaps, 1, __ATOMIC_RELAXED);
        if (s->leadsOff) __atomic_add_fetch(&leads, 1, __ATOMIC_RELAXED);
        if (rail) __atomic_add_fetch(&rails, 1, __ATOMIC_RELAXED);
        if (flat >= 250) __atomic_add_fetch(&flats, 1, __ATOMIC_RELAXED);
        if (invalid) __atomic_add_fetch(&nonfinite, 1, __ATOMIC_RELAXED);
        __atomic_store_n(&progress, 0, __ATOMIC_RELAXED);
        epoch++; used=0; return;
    }
    // if(!acquire()) return;
    if (!acquire()) {
        __atomic_add_fetch(&buffersBusy, 1, __ATOMIC_RELAXED);
        __atomic_store_n(&progress, 0, __ATOMIC_RELAXED);
        return;
    }
    current->x[used++]=s->filtered;
    if(used==ECG_WINDOW) finish(-1);
    __atomic_store_n(&progress, used, __ATOMIC_RELAXED);
}
void WindowTask_Replay(void) {
    static int index;
    static int64_t next;
    int64_t t=esp_timer_get_time();
    if(t<next || !acquire()) return;
    for(int i=0;i<ECG_WINDOW;i++) current->x[i]=ecg_replay[index][i];
    finish(index);
    index=(index+1)%3;
    next=t+10000000;
}
