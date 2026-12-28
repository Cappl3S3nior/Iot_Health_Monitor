#include "WindowTask.h"
#include "WindowModel.h"
#include "WindowQuality.h"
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
    // Keep raw and filtered samples together through the worker queue.
    uint16_t raw[ECG_WINDOW];
    bool longRun;
    // float left[ECG_CONTEXT], right[ECG_CONTEXT];
    float left[ECG_CONTEXT], right[ECG_CONTEXT + ECG_CLIP_LOOKAHEAD];
    uint16_t rightRaw[ECG_CONTEXT + ECG_CLIP_LOOKAHEAD];
    unsigned rightLength;
    bool hasLeft,hasRight;
    uint32_t epoch,seq;
    int64_t end_ms;
    int fixture;
} Frame;

static Frame buffers[2];
// // The sampler writes one block while the worker analyzes the previous one.
// // These frames are never taken from, or returned to, the inference pool.
// typedef struct {
    // Frame frame;
    // uint16_t raw[ECG_WINDOW];
    // uint32_t dropped;
// } ClipBlock;
// static ClipBlock clipBlocks[2];
// static bool clipPending;
// // A run straddling two windows can invalidate both. Hold the first
// // frame for at most 8 more samples before publishing a decision.
// #define MAX_CLIP_RUN 8U
// #define MAX_CLIP_PERMILLE 35U
// The completed Live frame waits 1.2 s for its right context.
// // The sampler owns it until enqueueFrame. Only clean adjacent samples qualify.
// The sampler owns the raw prefix until enqueueFrame. All correction and
// the previous corrected tail belong to the single inference worker.
#define MAX_CLIP_RUN ECG_MAX_CLIP_RUN
static unsigned future;
static bool waitingRun;
static float past[ECG_CONTEXT];
static bool pastValid;
static uint32_t pastEpoch;
static uint32_t pastSeq;
static Frame *tail;
static unsigned highRun;
static uint32_t rejectedClipping, droppedBlocks;
static QueueHandle_t pending,available;
static Frame *current;
static unsigned used,flat,prev_adc;
// static uint32_t epoch,seq,session,gaps,last_us;
static uint32_t epoch,seq,session,last_us;
static QueueHandle_t liveSamples;
static TaskHandle_t sampler;
static esp_timer_handle_t sampleTimer;
static bool inferenceEnabled;
// static uint32_t progress, gaps, leads, rails, flats, nonfinite, buffersBusy, streamDrops;
static uint32_t progress, gaps, leads, adcZero, adcMax, flats, nonfinite, buffersBusy, streamDrops;
static uint32_t rejectedWindows, queuedPredictions, skippedPredictions;
static uint32_t interruptedWindows;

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
    // liveSamples = xQueueCreate(160, sizeof(ECGSample));
    // Allow 2.56 s for a busy main loop, independently of the AI window.
    liveSamples = xQueueCreate(640, sizeof(ECGSample));
    if (!liveSamples) liveSamples = xQueueCreate(160, sizeof(ECGSample));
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

void WindowTask_GetStatus(ECGWindowStatus *status) {
    *status = (ECGWindowStatus){
        .boot_id = session,
        .buffer_samples = __atomic_load_n(&progress, __ATOMIC_RELAXED),
        .window_samples = ECG_WINDOW,
        .completed = __atomic_load_n(&seq, __ATOMIC_RELAXED),
        .interrupted = __atomic_load_n(&interruptedWindows, __ATOMIC_RELAXED),
        .gaps = __atomic_load_n(&gaps, __ATOMIC_RELAXED),
        .leads = __atomic_load_n(&leads, __ATOMIC_RELAXED),
        .adc_zero = __atomic_load_n(&adcZero, __ATOMIC_RELAXED),
        .adc_max = __atomic_load_n(&adcMax, __ATOMIC_RELAXED),
        .flat = __atomic_load_n(&flats, __ATOMIC_RELAXED),
        .invalid = __atomic_load_n(&nonfinite, __ATOMIC_RELAXED),
        .busy = __atomic_load_n(&buffersBusy, __ATOMIC_RELAXED),
        .stream_drop = __atomic_load_n(&streamDrops, __ATOMIC_RELAXED),
        .rejected = __atomic_load_n(&rejectedWindows, __ATOMIC_RELAXED),
        .clip_rejected = __atomic_load_n(&rejectedClipping, __ATOMIC_RELAXED),
        .queued = __atomic_load_n(&queuedPredictions, __ATOMIC_RELAXED),
        .skipped = __atomic_load_n(&skippedPredictions, __ATOMIC_RELAXED),
        .acquiring = liveSamples != NULL,
        .inference_enabled = inferenceEnabled,
    };
}

void WindowTask_LogStatus(void) {
    static int64_t lastLog;
    const int64_t now = esp_timer_get_time();
    if (now - lastLog < 5000000) return;
    lastLog = now;
    const unsigned long adc0 = __atomic_load_n(&adcZero, __ATOMIC_RELAXED);
    const unsigned long adc4095 = __atomic_load_n(&adcMax, __ATOMIC_RELAXED);
    // printf("[AI] buffer=%lu/%u gaps=%lu leads=%lu rails=%lu flat=%lu invalid=%lu busy=%lu stream_drop=%lu\n",
    printf("[AI] buffer=%lu/%u gaps=%lu leads=%lu rails=%lu ADC0=%lu ADC4095=%lu flat=%lu invalid=%lu busy=%lu stream_drop=%lu\n",
        (unsigned long)__atomic_load_n(&progress, __ATOMIC_RELAXED), (unsigned)ECG_WINDOW,
        (unsigned long)__atomic_load_n(&gaps, __ATOMIC_RELAXED),
        (unsigned long)__atomic_load_n(&leads, __ATOMIC_RELAXED),
        // (unsigned long)__atomic_load_n(&rails, __ATOMIC_RELAXED),
        adc0 + adc4095, adc0, adc4095,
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

// // Keep clipping in the diagnostic trace. A gap, lead loss or invalid value
// // interrupts the trace. Never block the 250 Hz sampler on analysis or MQTT.
// static void trackClipping(const ECGSample *s, bool interrupted) {
    // static unsigned index, count;
    // static uint32_t blockSeq, dropped;
    // if (interrupted) {
        // count = 0;
        // return;
    // }
    // ClipBlock *block = &clipBlocks[index];
    // block->raw[count] = s->raw;
    // block->frame.x[count++] = s->filtered;
    // if (count < ECG_WINDOW) return;
    // count = 0;
    // ++blockSeq;
    // if (__atomic_load_n(&clipPending, __ATOMIC_ACQUIRE)) {
        // ++dropped;
        // return;
    // }
    // Frame *frame = &block->frame;
    // frame->seq = blockSeq;
    // frame->end_ms = now_ms();
    // block->dropped = dropped;
    // __atomic_store_n(&clipPending, true, __ATOMIC_RELEASE);
    // if (xQueueSend(pending, &frame, 0) == pdTRUE) {
        // index ^= 1U;
    // } else {
        // ++dropped;
        // __atomic_store_n(&clipPending, false, __ATOMIC_RELEASE);
    // }
// }

// Only the worker calls this. Do not share the active sampling buffer.
static int prepareFrame(Frame *frame) {
    frame->hasLeft = false;
    if (frame->fixture >= 0) {
        pastValid=false;
        frame->hasRight=false;
        return 0;
    }
    int repaired=ecg_correct_clipping(frame->x,frame->raw,frame->longRun);
    if (repaired < 0) {
        pastValid=false;
        frame->hasRight=false;
        return repaired;
    }
    frame->hasLeft=pastValid && pastEpoch==frame->epoch && pastSeq+1U==frame->seq;
    if (frame->hasLeft) memcpy(frame->left,past,sizeof(past));
    memcpy(past,frame->x+ECG_WINDOW-ECG_CONTEXT,sizeof(past));
    pastEpoch=frame->epoch;
    pastSeq=frame->seq;
    pastValid=true;
    if (frame->hasRight && ecg_correct_prefix(frame->right,frame->rightRaw,frame->rightLength)<0)
        frame->hasRight=false;
    return repaired;
}

static void worker(void *arg) {
    (void)arg;
    ECGHistory hist={0};
    uint32_t previous=0;
    Frame *frame;
    for(;;){
        if(xQueueReceive(pending,&frame,portMAX_DELAY)!=pdTRUE) continue;
        // if (frame == &clipBlocks[0].frame || frame == &clipBlocks[1].frame) {
            // const ClipBlock *block = (const ClipBlock *)frame;
            // ECGClipReport report;
            // ecg_analyze_clipping(frame->x, block->raw, &report);
            // BackendWiFi_SendClipping(session, frame->seq, frame->end_ms, block->dropped, &report);
            // __atomic_store_n(&clipPending, false, __ATOMIC_RELEASE);
            // continue;
        // }
        // ECGClipReport report = {0};
        // const float *left = frame->fixture < 0 && frame->hasLeft ? frame->left : NULL;
        ECGClipReport report = {0};
        const int repaired = prepareFrame(frame);
        const float *left = frame->fixture < 0 && frame->hasLeft ? frame->left : NULL;
        const float *right = frame->fixture < 0 && frame->hasRight ? frame->right : NULL;
        if (frame->fixture < 0) {
            // ecg_analyze_clipping(frame->x, frame->raw, &report);
            // const unsigned clipped = report.adc_zero + report.adc_max;
            // const bool reject = clipped * 1000U > ECG_WINDOW * MAX_CLIP_PERMILLE ||
                                // report.longest_run > MAX_CLIP_RUN || frame->longRun;
            // const int repaired = ecg_correct_clipping(frame->x,frame->raw,frame->longRun);
            // prepareFrame already corrected this copy, including any right prefix.
            ecg_analyze_context(frame->x,left,right,frame->raw,&report);
            const unsigned clipped = report.adc_zero + report.adc_max;
            const bool reject = repaired < 0;
            printf("[AI] #%lu context=%u/%u ADC4095=%u estimated=%u reject=%u\n",
                   (unsigned long)frame->seq, left ? ECG_CONTEXT : 0U, right ? ECG_CONTEXT : 0U,
                   clipped, repaired>0 ? (unsigned)repaired : 0U, (unsigned)reject);
            BackendWiFi_SendClipping(session, frame->seq, frame->end_ms,
                __atomic_load_n(&droppedBlocks, __ATOMIC_RELAXED), &report, reject);
            if (reject) {
                hist.count = 0;
                __atomic_add_fetch(&rejectedWindows, 1, __ATOMIC_RELAXED);
                __atomic_add_fetch(&rejectedClipping, 1, __ATOMIC_RELAXED);
                printf("[AI] #%lu rejected clipping=%u/%u longest=%u cross_limit=%u\n",
                       (unsigned long)frame->seq, clipped, (unsigned)ECG_WINDOW,
                       report.longest_run, (unsigned)frame->longRun);
                xQueueSend(available, &frame, portMAX_DELAY);
                continue;
            }
        }
        if(previous!=frame->epoch || frame->fixture>=0) hist.count=0;
        previous=frame->epoch;
        ECGDecision result;
        int64_t start=esp_timer_get_time();
        // int ok=ecg_infer(frame->x,&hist,&result);
        int ok=ecg_infer_context(frame->x,left,right,&hist,&result);
        unsigned duration=(unsigned)(esp_timer_get_time()-start);
        if(ok){
            int i=frame->fixture;
            int matches=i<0 || (fabsf(result.af-ecg_reference[i][0])<.0002f &&
                               // fabsf(result.ect-ecg_reference[i][1])<.0002f);
                               fabsf(result.ect-ecg_reference[i][1])<.0002f &&
                               result.label==ecg_expected[i]);
            int sent=BackendWiFi_SendWindow(session,frame->seq,frame->end_ms,
                    // frame->x,&result,duration,i,matches);
                    frame->x,&result,duration,i,matches,i < 0 ? &report : NULL);
            if (i < 0) {
                uint32_t *counter = sent ? &queuedPredictions : &skippedPredictions;
                __atomic_add_fetch(counter, 1, __ATOMIC_RELAXED);
            }
            const char *labels[]={"Normal","AFib","Premature"};
            printf("[AI] #%lu %s R=%d AF=%.6f E=%.6f us=%u heap=%u stack=%u MQTT=%s %s\n",
                (unsigned long)frame->seq,labels[result.label],result.peaks,
                result.af,result.ect,duration,(unsigned)heap_caps_get_minimum_free_size(MALLOC_CAP_8BIT),
                (unsigned)uxTaskGetStackHighWaterMark(NULL),sent?"queued":"skipped",
                i<0?"LIVE":matches?"REPLAY PASS":"REPLAY FAIL");
        // } else printf("[AI] Invalid signal, history cleared\n");
        // } else printf("[AI] #%lu signal rejected: flat or fewer than 4 R peaks, history cleared\n",
        //               (unsigned long)frame->seq);
        } else {
            if (frame->fixture < 0) __atomic_add_fetch(&rejectedWindows, 1, __ATOMIC_RELAXED);
            printf("[AI] #%lu signal rejected: flat or fewer than 4 R peaks, history cleared\n",
                   (unsigned long)frame->seq);
        }
        xQueueSend(available,&frame,portMAX_DELAY);
    }
}
bool WindowTask_Begin(void) {
    printf("[AI] Model %s, PA3+ Adaptive, history=%d\n",ecg_model_id,ECG_HISTORY);
    session=esp_random();
    available=xQueueCreate(2,sizeof(Frame *));
    // pending=xQueueCreate(2,sizeof(Frame *));
    // pending=xQueueCreate(3,sizeof(Frame *)); // Two AI frames plus at most one diagnostic.
    pending=xQueueCreate(2,sizeof(Frame *)); // Both frames now carry their own diagnostics.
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
static void enqueueFrame(Frame *frame) {
    if (xQueueSend(pending, &frame, 0) != pdTRUE) {
        __atomic_add_fetch(&droppedBlocks, 1, __ATOMIC_RELAXED);
        xQueueSend(available, &frame, 0);
        ++epoch;
    }
}

static void finish(int fixture) {
    current->epoch=epoch;
    // current->seq=++seq;
    current->seq=__atomic_add_fetch(&seq, 1, __ATOMIC_RELAXED);
    current->end_ms=now_ms();
    current->fixture=fixture;
    // if(xQueueSend(pending,&current,0)==pdTRUE) current=NULL;
    // else epoch++;
    // if (fixture < 0 && highRun && highRun <= MAX_CLIP_RUN) tail = current;
    // else enqueueFrame(current);
    if (fixture < 0) {
        // current->hasLeft = pastValid && pastEpoch==epoch;
        // if (current->hasLeft) memcpy(current->left,past,sizeof(past));
        // pastValid = true;
        // for (unsigned i=ECG_WINDOW-ECG_CONTEXT;i<ECG_WINDOW;++i)
            // if (current->raw[i]>=4095) pastValid=false;
        // if (pastValid) memcpy(past,current->x+ECG_WINDOW-ECG_CONTEXT,sizeof(past));
        // pastEpoch=epoch;
        current->hasLeft=false;
        current->rightLength=0;
        current->hasRight=false;
        tail=current;
        future=0;
        // waitingRun=false;
    // } else {
        // pastValid=false;
        // enqueueFrame(current);
    // }
        waitingRun=highRun>0;
    } else {
        enqueueFrame(current);
    }
    current = NULL;
    used=0;
}
void WindowTask_Push(const ECGSample *s) {
    // Never splice across filter resets, gaps, clipping or electrode loss.
    // Only short high-rail runs are eligible for the experimental Live path.
    int gap=s->missedSample || (last_us && s->timestampUs-last_us>=8000U);
    last_us=s->timestampUs;
    flat=s->raw==prev_adc?flat+1:1; prev_adc=s->raw;
    const bool rail = s->raw == 0 || s->raw >= 4095;
    const bool invalid = !isfinite(s->filtered);
    // trackClipping(s, gap || s->leadsOff || invalid);
    if (rail) {
        uint32_t *counter = s->raw == 0 ? &adcZero : &adcMax;
        __atomic_add_fetch(counter, 1, __ATOMIC_RELAXED);
    }
    // ADC0 remains a hard reset. The trial data only covered ADC4095.
    const bool interrupted = gap || s->leadsOff || s->raw == 0 || flat >= 250 || invalid;
    highRun = !interrupted && s->raw >= 4095 ? highRun + 1U : 0;
    // if (tail && (!highRun || highRun > MAX_CLIP_RUN)) {
        // tail->longRun |= highRun > MAX_CLIP_RUN;
        // enqueueFrame(tail);
        // tail = NULL;
    // }
    if (tail) {
        // A plateau crossing the boundary must be checked as a single run.
        // if (future==0 && tail->raw[ECG_WINDOW-1]>=4095 && (interrupted || rail)) {
            // if (interrupted || highRun>MAX_CLIP_RUN) tail->longRun=true;
            // else waitingRun=true;
        // }
        // if (!interrupted && !rail && !waitingRun) tail->right[future++]=s->filtered;
        // const bool waitMore = waitingRun && highRun && highRun<=MAX_CLIP_RUN;
        // if (!waitMore && (interrupted || rail || waitingRun || future==ECG_CONTEXT)) {
            // tail->hasRight = future==ECG_CONTEXT;
        if (waitingRun && (interrupted || highRun>MAX_CLIP_RUN)) tail->longRun=true;
        if (!rail) waitingRun=false;
        const bool unusable=interrupted || highRun>MAX_CLIP_RUN;
        if (!unusable) {
            tail->rightRaw[future]=s->raw;
            tail->right[future++]=s->filtered;
        }
        // In the common case, release after exactly 300 samples. If the
        // last two contain a plateau, wait for both shoulders (at most 9 extra).
        const bool complete=future>=ECG_CONTEXT &&
            ((tail->rightRaw[future-1]<4095 && tail->rightRaw[future-2]<4095) ||
             future==ECG_CONTEXT+ECG_CLIP_LOOKAHEAD);
        if (unusable || complete) {
            tail->rightLength=future;
            tail->hasRight=complete && !unusable;
            enqueueFrame(tail);
            tail=NULL;
        }
    }
    // if(gap || s->leadsOff || s->raw==0 || s->raw>=4095 || flat>=250 || !isfinite(s->filtered)){
    // if (gap || s->leadsOff || rail || flat >= 250 || invalid) {
    if (interrupted) {
        // if(gap) gaps++;
        // if(used || gap) printf("[AI] reset n=%u gaps=%lu off=%u raw=%u\n",
        //     used,(unsigned long)gaps,(unsigned)s->leadsOff,(unsigned)s->raw);
        // Count the discarded partial window only once.
        if (used) __atomic_add_fetch(&interruptedWindows, 1, __ATOMIC_RELAXED);
        if (gap) __atomic_add_fetch(&gaps, 1, __ATOMIC_RELAXED);
        if (s->leadsOff) __atomic_add_fetch(&leads, 1, __ATOMIC_RELAXED);
        // if (rail) __atomic_add_fetch(&rails, 1, __ATOMIC_RELAXED);
        // if (rail) {
            // uint32_t *counter = s->raw == 0 ? &adcZero : &adcMax;
            // __atomic_add_fetch(counter, 1, __ATOMIC_RELAXED);
        // }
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
    if (used == 0) current->longRun = false;
    if (highRun > MAX_CLIP_RUN) current->longRun = true;
    current->raw[used] = s->raw;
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
