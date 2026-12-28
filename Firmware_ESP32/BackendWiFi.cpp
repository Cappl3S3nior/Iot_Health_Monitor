#include "BackendWiFi.h"
#include "WindowWeights.h"
#include "WindowTask.h"
#include <mbedtls/base64.h>

#include <Arduino.h>
#include <WiFi.h>
#include <esp_transport_tcp.h>
#include <math.h>
#include <mqtt_client.h>
#include <sys/time.h>
#include <time.h>

// Cùng mã thiết bị và hai topic mà serial_to_mqtt_bridge.py đã dùng.
#define DEVICE_CODE "esp32_01"
static const char ECG_TOPIC[] = "healthcare/" DEVICE_CODE "/ecg";
static const char TELEMETRY_TOPIC[] = "healthcare/" DEVICE_CODE "/telemetry";
static const uint16_t MQTT_PORT = 1883;
// static const uint32_t TELEMETRY_INTERVAL_MS = 3000;
static PulseState lastPulseState = PULSE_UNAVAILABLE;
static const size_t SAMPLES_PER_PACKET = 50; // 250 Hz, mỗi gói dài 200 ms.
static const int MQTT_POLL_INTERVAL_MS = 25;

static esp_mqtt_client_handle_t client = NULL;
static esp_transport_handle_t pacedTransport = NULL;
static bool mqttStarted = false;
static bool ready = false;
static uint32_t lastWifiAttemptMs;
static uint32_t lastTelemetryMs;
// Sau khi lọc, ECG dao động quanh 0 nên cần giữ cả dấu âm và phần thập phân.
static float ecgBuffer[SAMPLES_PER_PACKET];
static size_t ecgCount;
// static uint32_t lastSampleUs;
static uint32_t lastSampleUs, lastSampleIndex;
static float latestEcg;
static bool hasEcg;

// Callback chạy trong thư viện MQTT. Chỉ chia sẻ một cờ với loop() của Arduino.
static bool mqttConnected;
static void onMqttEvent(void *, esp_event_base_t, int32_t eventId, void *)
{
    if (eventId == MQTT_EVENT_CONNECTED || eventId == MQTT_EVENT_DISCONNECTED) {
        __atomic_store_n(&mqttConnected, eventId == MQTT_EVENT_CONNECTED, __ATOMIC_RELEASE);
    }
}

// Dùng TCP của ESP-IDF. Lớp này chỉ rút ngắn lần chờ đọc giữa các lượt xử lý MQTT.
static esp_transport_handle_t getTcpTransport(esp_transport_handle_t transport)
{
    return (esp_transport_handle_t)esp_transport_get_context_data(transport);
}

static int connectTcp(esp_transport_handle_t transport, const char *host, int port, int timeoutMs)
{
    return esp_transport_connect(getTcpTransport(transport), host, port, timeoutMs);
}

static int readTcp(esp_transport_handle_t transport, char *data, int length, int timeoutMs)
{
    return esp_transport_read(getTcpTransport(transport), data, length, timeoutMs);
}

static int writeTcp(esp_transport_handle_t transport, const char *data, int length, int timeoutMs)
{
    return esp_transport_write(getTcpTransport(transport), data, length, timeoutMs);
}

static int closeTcp(esp_transport_handle_t transport)
{
    return esp_transport_close(getTcpTransport(transport));
}

static int pollTcpRead(esp_transport_handle_t transport, int timeoutMs)
{
    // ESP-MQTT có thể chờ 1000 ms ở đây dù ECG đã có gói mới trong hàng đợi.
    if (timeoutMs < 0 || timeoutMs > MQTT_POLL_INTERVAL_MS) {
        timeoutMs = MQTT_POLL_INTERVAL_MS;
    }
    return esp_transport_poll_read(getTcpTransport(transport), timeoutMs);
}

static int pollTcpWrite(esp_transport_handle_t transport, int timeoutMs)
{
    return esp_transport_poll_write(getTcpTransport(transport), timeoutMs);
}

static int destroyTcp(esp_transport_handle_t transport)
{
    pacedTransport = NULL;
    return esp_transport_destroy(getTcpTransport(transport));
}

static esp_transport_handle_t createMqttTransport()
{
    esp_transport_handle_t tcp = esp_transport_tcp_init();
    if (!tcp) {
        return NULL;
    }
    esp_transport_handle_t transport = esp_transport_init();
    if (!transport) {
        esp_transport_destroy(tcp);
        return NULL;
    }
    esp_transport_set_context_data(transport, tcp);
    esp_transport_set_func(transport, connectTcp, readTcp, writeTcp, closeTcp,
                           pollTcpRead, pollTcpWrite, destroyTcp);
    return transport;
}

bool BackendWiFi_Begin(const char *ssid, const char *password, const char *broker)
{
    if (client != NULL) {
        return true;
    }
    if (!ssid || !ssid[0] || !password || !broker || !broker[0]) {
        return false;
    }

    // Mosquitto của project cho phép kết nối TCP 1883 không cần tài khoản.
    esp_mqtt_client_config_t config = {};
    config.broker.address.hostname = broker;
    config.broker.address.port = MQTT_PORT;
    config.broker.address.transport = MQTT_TRANSPORT_OVER_TCP;
    config.credentials.client_id = DEVICE_CODE;
    config.network.reconnect_timeout_ms = 5000;
    pacedTransport = createMqttTransport();
    if (!pacedTransport) {
        return false;
    }
    config.network.transport = pacedTransport;
    // config.outbox.limit = 4096; // Giới hạn RAM khi mạng chậm.
    config.outbox.limit = 24576; // One lossless 10 s payload plus live traffic.
    client = esp_mqtt_client_init(&config);
    if (!client) {
        // MQTT giải phóng transport nếu đã nhận quyền quản lý trước khi khởi tạo lỗi.
        if (pacedTransport) {
            esp_transport_destroy(pacedTransport);
        }
        return false;
    }
    if (esp_mqtt_client_register_event(client, MQTT_EVENT_ANY, onMqttEvent, NULL) != ESP_OK) {
        esp_mqtt_client_destroy(client);
        client = NULL;
        return false;
    }

    // Bắt đầu kết nối rồi trả ngay cho setup() để cảm biến có thể chạy khi mất mạng.
    WiFi.mode(WIFI_STA);
    WiFi.setAutoReconnect(true);
    WiFi.begin(ssid, password);
    lastWifiAttemptMs = millis();
    Serial.println("[WiFi] Dang ket noi...");
    return true;
}

// Bridge cũ đóng dấu thời gian tại PC. ESP32 dùng NTP và ghi giờ Việt Nam
// kèm mili giây để phân biệt các gói ECG trong cùng một giây.
// static void makeTimestamp(char timestamp[32])
static void makeTimestamp(char timestamp[32], uint32_t ageUs = 0)
{
    struct timeval now;
    gettimeofday(&now, NULL);
    // Date the last acquisition, even when the main loop drains a backlog.
    now.tv_sec -= ageUs / 1000000U;
    now.tv_usec -= (long)(ageUs % 1000000U);
    if (now.tv_usec < 0) {
        now.tv_usec += 1000000;
        --now.tv_sec;
    }
    const time_t vietnamTime = now.tv_sec + 7 * 3600;
    struct tm local;
    gmtime_r(&vietnamTime, &local);
    strftime(timestamp, 20, "%Y-%m-%dT%H:%M:%S", &local);
    const unsigned milliseconds = (unsigned)(now.tv_usec / 1000) % 1000;
    snprintf(timestamp + 19, 13, ".%03u+07:00", milliseconds);
}

static void publish(const char *topic, const char *json)
{
    // QoS 1 cho broker trả PUBACK để task MQTT xử lý gói kế tiếp ngay khi có phản hồi.
    // Chỉ xếp gói ở đây để vòng lấy mẫu ECG tiếp tục chạy trong lúc MQTT gửi.
    const int result = esp_mqtt_client_enqueue(client, topic, json, 0, 1, 0, true);
    if (result < 0) {
        // -2 là hàng đợi đầy. In mã lỗi và topic để biết gói nào bị bỏ.
        Serial.printf("[MQTT] Bo goi %s (ma %d, hang doi %d byte)\n",
                      topic, result, esp_mqtt_client_get_outbox_size(client));
    }
}

static void sendEcgPacket()
{
    char timestamp[32];
    // makeTimestamp(timestamp);
    makeTimestamp(timestamp, (uint32_t)micros() - lastSampleUs);
    ECGWindowStatus ai;
    WindowTask_GetStatus(&ai);
    const uint32_t first = lastSampleIndex - (uint32_t)ecgCount + 1U;
    // Chừa chỗ cho dấu âm, hai chữ số thập phân và dấu phẩy giữa các mẫu.
    // char json[160 + 12 * SAMPLES_PER_PACKET];
    char json[224 + 12 * SAMPLES_PER_PACKET];
    size_t used = snprintf(json, sizeof(json),
        "{\"device_code\":\"" DEVICE_CODE "\",\"timestamp\":\"%s\","
        // "\"sampling_rate\":%u,\"samples\":[", timestamp, ECG_SAMPLE_RATE_HZ);
        "\"sampling_rate\":%u,\"boot_id\":%lu,\"first_sample\":%lu,\"samples\":[",
        timestamp, ECG_SAMPLE_RATE_HZ, (unsigned long)ai.boot_id, (unsigned long)first);

    // for (size_t i = 0; i < SAMPLES_PER_PACKET; ++i) {
    for (size_t i = 0; i < ecgCount; ++i) {
        const int length = snprintf(json + used, sizeof(json) - used, "%s%.2f",
                                    i == 0 ? "" : ",", ecgBuffer[i]);
        // Phải còn chỗ cho dấu đóng mảng, đóng đối tượng và ký tự kết thúc chuỗi.
        if (length <= 0 || (size_t)length + 3 > sizeof(json) - used) {
            return;
        }
        used += length;
    }
    snprintf(json + used, sizeof(json) - used, "]}");
    publish(ECG_TOPIC, json);
}

void BackendWiFi_AddECG(const ECGSample *sample)
{
    if (!ready || !sample) {
        return;
    }
    // Không ghép hai đoạn sóng cách nhau bởi một khoảng mất mẫu vào cùng một gói.
    // if (sample->timestampUs - lastSampleUs >= 2 * (1000000UL / ECG_SAMPLE_RATE_HZ)) {
    if (ecgCount && (sample->sampleIndex != lastSampleIndex + 1U || sample->missedSample)) {
        // Preserve the prefix before a discontinuity, even if shorter than 50.
        sendEcgPacket();
        ecgCount = 0;
    }
    lastSampleUs = sample->timestampUs;
    lastSampleIndex = sample->sampleIndex;
    // ECG_Read() đã xử lý mất điện cực. Cả hai topic dùng cùng một giá trị.
    latestEcg = sample->filtered;
    if (!isfinite(latestEcg)) {
        // JSON không nhận NaN/Inf. Bỏ đoạn dở để không ghép các mẫu cách quãng.
        ecgCount = 0;
        hasEcg = false;
        return;
    }
    hasEcg = true;
    ecgBuffer[ecgCount++] = latestEcg;
    if (ecgCount == SAMPLES_PER_PACKET) {
        sendEcgPacket();
        ecgCount = 0;
    }
}

// Main đặt BPM và SpO2 về 0 khi nhấc ngón tay. Backend hiểu null là chưa đo.
static const char *measurement(float value, char buffer[16])
{
    if (!isfinite(value) || value <= 0) {
        return "null";
    }
    const int length = snprintf(buffer, 16, "%.2f", value);
    return length > 0 && length < 16 ? buffer : "null";
}

static void sendTelemetry(const Telemetry *values)
{
    char timestamp[32], hr[16], oxygen[16], sbp[16], dbp[16], temp[16], ecg[16];
    makeTimestamp(timestamp);
    // Không dùng measurement() cho ECG vì giá trị âm và 0 đều hợp lệ.
    const int ecgLength = snprintf(ecg, sizeof(ecg), "%.2f", latestEcg);
    const bool validEcg = hasEcg && ecgLength > 0 && (size_t)ecgLength < sizeof(ecg);
    // Giữ BPM bằng số 0 trong JSON khi không có ngón tay.
    // const char *heartRate = values->heartRate == 0.0f ? "0" : measurement(values->heartRate, hr);
    const char *heartRate = values->pulseState == PULSE_NO_CONTACT ? "0" :
        values->pulseState == PULSE_VALID ? measurement(values->heartRate, hr) : "null";
    // Chưa có phép đo chất lượng tín hiệu và pin, giữ đủ hai khóa với giá trị null.
    // char json[384];
    ECGWindowStatus ai;
    WindowTask_GetStatus(&ai);
    // char json[768];
    // char json[896];
    char json[1024];
    const int length = snprintf(json, sizeof(json),
        "{\"device_code\":\"" DEVICE_CODE "\",\"timestamp\":\"%s\","
        "\"heart_rate\":%s,\"spo2\":%s,\"systolic_bp\":%s,\"diastolic_bp\":%s,"
        // "\"body_temp\":%s,\"ecg_value\":%s,\"signal_quality\":null,\"battery_level\":null}",
        "\"body_temp\":%s,\"ecg_value\":%s,\"signal_quality\":null,\"battery_level\":null,"
        "\"pulse_state\":\"%s\","
        "\"ai_status\":{\"boot_id\":%lu,\"buffer_samples\":%lu,\"window_samples\":%lu,"
        "\"gaps\":%lu,\"leads\":%lu,\"adc_zero\":%lu,\"adc_max\":%lu,\"flat\":%lu,"
        "\"invalid\":%lu,\"busy\":%lu,\"stream_drop\":%lu,\"rejected\":%lu,"
        // "\"clip_rejected\":%lu,"
        "\"clip_rejected\":%lu,\"completed\":%lu,\"interrupted\":%lu,"
        "\"queued\":%lu,\"skipped\":%lu,\"acquiring\":%s,\"inference_enabled\":%s}}",
        timestamp, heartRate, measurement(values->spo2, oxygen),
        measurement(values->systolicBP, sbp), measurement(values->diastolicBP, dbp),
        // measurement(values->bodyTemp, temp), validEcg ? ecg : "null");
        measurement(values->bodyTemp, temp), validEcg ? ecg : "null",
        pulse_name(values->pulseState),
        (unsigned long)ai.boot_id, (unsigned long)ai.buffer_samples, (unsigned long)ai.window_samples,
        (unsigned long)ai.gaps, (unsigned long)ai.leads, (unsigned long)ai.adc_zero,
        (unsigned long)ai.adc_max, (unsigned long)ai.flat, (unsigned long)ai.invalid,
        (unsigned long)ai.busy, (unsigned long)ai.stream_drop, (unsigned long)ai.rejected,
        // (unsigned long)ai.clip_rejected,
        (unsigned long)ai.clip_rejected, (unsigned long)ai.completed, (unsigned long)ai.interrupted,
        (unsigned long)ai.queued, (unsigned long)ai.skipped,
        ai.acquiring ? "true" : "false", ai.inference_enabled ? "true" : "false");
    if (length > 0 && (size_t)length < sizeof(json)) {
        publish(TELEMETRY_TOPIC, json);
    }
    hasEcg = false;
}

void BackendWiFi_Loop(const Telemetry *values)
{
    if (!client) {
        return;
    }
    const uint32_t nowMs = millis();
    const bool wifiConnected = WiFi.status() == WL_CONNECTED;
    if (!wifiConnected && nowMs - lastWifiAttemptMs >= 15000) {
        lastWifiAttemptMs = nowMs;
        WiFi.reconnect();
        Serial.println("[WiFi] Dang thu ket noi lai");
    }
    if (wifiConnected && !mqttStarted) {
        configTime(0, 0, "pool.ntp.org", "time.google.com");
        Serial.println("[WiFi] Da ket noi, dang cho MQTT va gio NTP");
        if (esp_mqtt_client_start(client) != ESP_OK) {
            esp_mqtt_client_destroy(client);
            client = NULL;
            Serial.println("[MQTT] Loi khoi dong");
            return;
        }
        mqttStarted = true;
    }

    // Chờ đồng hồ hợp lệ (từ năm 2024) để tránh lưu dữ liệu với thời gian năm 1970.
    const bool online = wifiConnected && __atomic_load_n(&mqttConnected, __ATOMIC_ACQUIRE)
                        && time(NULL) >= 1704067200;
    if (ready != online) {
        // ready = online;
        __atomic_store_n(&ready, online, __ATOMIC_RELEASE);
        ecgCount = 0;
        hasEcg = false;
        lastTelemetryMs = nowMs;
        Serial.println(ready ? "[MQTT] San sang gui ECG va telemetry" : "[MQTT] Mat ket noi");
    }
    // if (ready && values && nowMs - lastTelemetryMs >= TELEMETRY_INTERVAL_MS) {
    if (ready && values && pulse_due(nowMs, lastTelemetryMs, values->pulseState, lastPulseState)) {
        lastPulseState = values->pulseState;
        lastTelemetryMs = nowMs;
        sendTelemetry(values);
    }
}

// A diagnostic packet never enters the prediction or telemetry topics.
void BackendWiFi_SendClipping(uint32_t session, uint32_t seq, int64_t endMs,
    // uint32_t dropped, const ECGClipReport *r)
    uint32_t dropped, const ECGClipReport *r, bool rejected)
{
    if (!__atomic_load_n(&ready, __ATOMIC_ACQUIRE) || endMs < 1704067200000LL) return;
    char json[640];
    const int n = snprintf(json, sizeof(json),
        "{\"device_code\":\"" DEVICE_CODE "\",\"boot_id\":%lu,\"seq\":%lu,"
        "\"end_ms\":%lld,\"sampling_rate\":%u,\"samples\":%u,\"dropped\":%lu,"
        "\"clip_rejected\":%s,"
        "\"adc_zero\":%u,\"adc_max\":%u,\"runs\":%u,\"singletons\":%u,"
        "\"longest_run\":%u,\"longest_clean\":%u,\"prefix\":%u,\"suffix\":%u,"
        "\"r_peaks\":%u,\"radius_samples\":%u,\"r_near_clip\":%u,\"clipped_near_r\":%u}",
        (unsigned long)session, (unsigned long)seq, (long long)endMs,
        (unsigned)ECG_SAMPLE_RATE_HZ, (unsigned)ECG_WINDOW, (unsigned long)dropped,
        rejected ? "true" : "false",
        r->adc_zero, r->adc_max, r->runs, r->singletons,
        r->longest_run, r->longest_clean, r->prefix, r->suffix,
        r->r_peaks, (unsigned)ECG_CLIP_RADIUS, r->r_near_clip, r->clipped_near_r);
    if (n > 0 && (size_t)n < sizeof(json)) {
        publish("healthcare/" DEVICE_CODE "/clipping", json);
    }
}

// Called only by the AI worker. A QoS 1 frame contains the exact little-endian
// float32 samples fed into the model, independent of the live 50-sample packets.
bool BackendWiFi_SendWindow(uint32_t session, uint32_t seq, int64_t endMs,
    // const float *signal, const ECGDecision *r, unsigned durationUs, int fixture, bool matches)
    const float *signal, const ECGDecision *r, unsigned durationUs, int fixture, bool matches,
    const ECGClipReport *clip)
{
    if (!__atomic_load_n(&ready, __ATOMIC_ACQUIRE) || endMs < 1704067200000LL) return false;
    static char packet[14000];
    char quality[192] = "";
    if (fixture < 0) {
        if (!clip) return false;
        const int size = snprintf(quality, sizeof(quality),
            "\"clipping\":{\"adc_max\":%u,\"longest_run\":%u,\"clipped_near_r\":%u,"
            "\"r_near_clip\":%u,\"radius_samples\":%u},",
            clip->adc_max, clip->longest_run, clip->clipped_near_r,
            clip->r_near_clip, (unsigned)ECG_CLIP_RADIUS);
        if (size <= 0 || (size_t)size >= sizeof(quality)) return false;
    }
    static const char *labels[] = {"Normal", "AFib", "Premature"};
    const int n = snprintf(packet, sizeof(packet),
        "{\"device_code\":\"" DEVICE_CODE "\",\"window_id\":\"%08lx-%lu\","
        "\"end_ms\":%lld,\"model\":\"%s\",\"label\":\"%s\","
        "\"af\":%.9g,\"ect\":%.9g,\"peaks\":%d,\"duration_us\":%u,"
        // "\"fixture\":%d,\"verified\":%s,\"samples_f32\":\"",
        "\"fixture\":%d,\"verified\":%s,%s\"samples_f32\":\"",
        (unsigned long)session, (unsigned long)seq, (long long)endMs,
        ecg_model_id, labels[r->label], r->af, r->ect, r->peaks, durationUs,
        // fixture, fixture < 0 ? "null" : matches ? "true" : "false");
        fixture, fixture < 0 ? "null" : matches ? "true" : "false", quality);
    if (n <= 0 || (size_t)n >= sizeof(packet)-3) return false;
    size_t bytes = 0;
    if (mbedtls_base64_encode((unsigned char*)packet+n, sizeof(packet)-n-3,
                              &bytes, (const unsigned char*)signal, ECG_WINDOW*sizeof(float))) return false;
    memcpy(packet+n+bytes, "\"}", 3);
    return esp_mqtt_client_enqueue(client, "healthcare/" DEVICE_CODE "/prediction",
                                   packet, 0, 1, 0, true) >= 0;
}
