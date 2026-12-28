# PA3+ Adaptive trên ESP32-S3

## Nạp bằng Arduino IDE

1. Mở `Firmware_ESP32/Firmware_ESP32.ino` ngay trong thư mục gốc của sketch. Giữ tất cả các file C, C++ và header bên cạnh. `Main.cpp` chứa `setup()` và `loop()`. Sketch dài tên `IoT_Remote_Cardiovascular_Monitoring_Framework.ino` được giữ trong `#if 0` để tránh định nghĩa trùng.
2. Cấu hình dùng để kiểm tra là ESP32S3 Dev Module với ESP32 Arduino Core 3.2.0. Thư viện ngoài gồm Adafruit GFX, Adafruit SSD1306 và Adafruit BusIO. Chọn đúng board và cổng kết nối của bạn. Giữ cấu hình USB và PSRAM đã chạy ổn trên bo.
3. Nếu cần dashboard, kiểm tra Wi-Fi và địa chỉ broker của mạng thử trong `Main.cpp`. Giữ kín thông tin này. Dùng backend, MQTT và dashboard sẵn có. Để đối chiếu bằng Serial chỉ cần chạy Replay.
4. Trong `WindowTask.h`, để `#define ECG_REPLAY_MODE 1`, Upload và mở Serial Monitor 115200 baud. Không cần chạy script build hay chép checkpoint Python vào bo.
5. Đợi `[AI] ready mode=REPLAY` và ba dòng `REPLAY PASS` cách nhau khoảng 10 giây. Mỗi cửa sổ khởi đầu với lịch sử trống. PASS yêu cầu hai điểm số khớp Python trong sai số dưới 0,0002 và nhãn khớp kết quả Python. Nhãn tham chiếu dataset là một phép so sánh riêng.
6. Sau khi kiểm tra Replay, đặt `#define ECG_REPLAY_MODE 0` rồi nạp lại nếu muốn thử Live. Kiểm tra `[AI] ready mode=LIVE`. Chọn **Live** trong bộ lọc nguồn trên dashboard. Nếu `MQTT=skipped`, kiểm tra Wi-Fi, broker và đồng bộ NTP. `MQTT=queued` cho biết firmware đã xếp gói vào hàng đợi.
7. Live lấy mẫu 250 Hz, dùng 2.500 mẫu trung tâm và chờ thêm 300 mẫu bên phải. Khi tín hiệu liên tục, kết quả đầu tiên đến sau khoảng 11,2 giây cộng thời gian tính toán, các kết quả tiếp theo cách nhau 10 giây. Theo dõi `buffer`, `gaps`, `leads`, `ADC0`, `ADC4095`, `reject` và log số đỉnh R. Thiếu 4 đỉnh R, tín hiệu lỗi hoặc clipping vượt giới hạn có thể làm cửa sổ bị loại.

## Mốc đối chiếu cho bản dual-v1-759948ef8d5a

| Mẫu MITDB | Nhãn dự đoán | Đỉnh R | AF | E |
|---|---|---:|---:|---:|
| 100, giây 10–20 | Normal | 12 | 0,007300 | 0,005630 |
| 203, giây 10–20 | AFib | 16 | 0,999791 | 0,311722 |
| 100, giây 180–190 | Premature | 13 | 0,033390 | 0,993727 |

Các mốc trên lấy từ bản C chạy trên máy. Nếu train lại và đổi mã băm, hãy dùng kết quả mới của `AI.tests.test_window_port` làm mốc.

## Kiểm tra trên máy

Chạy từ thư mục gốc với môi trường Python của project. Hai lệnh đầu cần GCC. Hai lệnh cuối đọc API cục bộ khi ESP32 đang gửi đúng nguồn tương ứng.

```powershell
.\.venv\Scripts\python.exe -B -m AI.tests.test_window_port --full
.\.venv\Scripts\python.exe -B -m AI.tests.test_window_quality
.\.venv\Scripts\python.exe -B -m AI.tests.test_window_stream
.\.venv\Scripts\python.exe -B -m AI.scripts.verify_windows --source replay
.\.venv\Scripts\python.exe -B -m AI.scripts.verify_windows --source live
```

Live cần ít nhất ba cửa sổ liên tiếp để so điểm và đỉnh R của cửa sổ giữa. Để kiểm tra cả nhãn, công cụ chờ 17 kết quả có đủ ngữ cảnh trước cửa sổ đang xét. Chuỗi 20 cửa sổ liên tục đủ cho lần kiểm tra nhãn đầu tiên. Nếu mất gói hoặc đổi phiên, công cụ đợi lại lịch sử. Khi không có nhãn tham chiếu độc lập trên AD8232, các phép so sánh này chỉ kiểm tra tính nhất quán khi triển khai.

## Model và dữ liệu

- `AI/preprocessing/adaptive_features.py` bổ sung tám đặc trưng trước QRS vào 119 đặc trưng RR và hình thái. Hai giá trị tin cậy điều khiển mức giảm ảnh hưởng của tám đặc trưng khi thấy nhiều cặp ngắn–dài có tương phản hình thái.
- `AI/models/adaptive.py` chạy hai mạng nhị phân Rhythm (127 → 32 → 16 → 1) và Ectopic (61 → 32 → 16 → 1). Fusion (9 → 16 → 3) dùng điểm hiện tại cùng tối đa 12 cửa sổ trước. Khi phát hiện chuyển nhịp, Fusion bỏ lịch sử cũ. Mất tín hiệu làm xóa lịch sử. Hai điểm hiển thị trên dashboard không phải là ba xác suất của Fusion.
- `Firmware_ESP32/WindowModel.c` chạy suy luận FP32. `WindowWeights.c` chứa 7.775 số FP32 gồm hệ số chuẩn hóa, trọng số và bias, cùng ba đoạn Replay. Định dạng MQTT vẫn dùng tiền tố `dual-v1-`. Phần băm sau tiền tố xác định bộ trọng số.
- Seed mặc định 42. Bộ phát triển gồm train và validation theo `split_dataset.py`. Mỗi lần chia loại cả nhóm bệnh nhân ra khỏi huấn luyện và chọn lại 4.500 cửa sổ AFib AFDB. MITDB 201 và 202 đi cùng nhau. Các đoạn AFDB `(N` ổn định chỉ dùng làm âm tính cho Rhythm. Ectopic chỉ dùng MITDB. Fusion học từ dự đoán ngoài fold. Tập test được giữ riêng.
- Chạy `--cv` để kiểm tra chéo trên bộ phát triển mà không ghi trọng số. Chạy lệnh thứ hai bên dưới chỉ khi muốn train và ghi lại `AI/models/windows.pt` cùng `Firmware_ESP32/WindowWeights.c`. Sau đó kiểm tra lại và nạp lại bo. Bản cũ nằm ở `AI/models/legacy/`. Git bỏ qua các file `.pt`. Hãy giữ checkpoint cục bộ khi cần so sánh.

```powershell
.\.venv\Scripts\python.exe -B -m AI.scripts.train_adaptive --cv --seed 42
.\.venv\Scripts\python.exe -B -m AI.scripts.train_adaptive --seed 42
```

Các cửa sổ validation cũ đã tham gia lần train cuối. Kết quả so C với Python trên các cửa sổ này không đo khả năng tổng quát hóa. Đây là bản thử nghiệm kỹ thuật, chưa được xác thực để chẩn đoán.
