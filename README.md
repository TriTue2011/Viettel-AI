# Viettel AI TTS, STT & Nhận dạng biển số cho Home Assistant

Custom component `viettel_ai` tích hợp dịch vụ **chuyển văn bản thành giọng nói (TTS)**, **nhận dạng giọng nói (STT)** tiếng Việt và **nhận dạng biển số xe (ANPR)** thông qua API [Viettel AI](https://viettelai.vn).

- Hỗ trợ mục tiêu **Home Assistant 2026.12.2** (tương thích ngược theo `hacs.json`).
- Tích hợp đầy đủ với **Assist pipeline** (cả STT và TTS).
- Hỗ trợ song song hai nguồn API (**Gói Trải nghiệm** và **Model Hub**) với cơ chế tự động chuyển nguồn dự phòng.
- Không yêu cầu thư viện Python bên ngoài (`requirements: []`), sử dụng sẵn `aiohttp` của Home Assistant.

## Hai nguồn API được hỗ trợ

| Nguồn | Địa chỉ gốc (Base URL) | Xác thực | Dịch vụ hỗ trợ |
| --- | --- | --- | --- |
| **Gói Trải nghiệm** (`trai_nghiem`) | `https://viettelai.vn` | Token lấy tại [dashboard/token](https://viettelai.vn/dashboard/token) | TTS (`/tts/speech_synthesis`), STT (`/asr/recognize`), danh sách giọng (`/tts/voices`), ANPR (`/plate/detect_plate`) |
| **Model Hub** (`model_hub`) | `https://viettelai.vn/model-as-a-service/v1` | Header `Authorization: Bearer <API_KEY>` (chuẩn OpenAI) | TTS (`/audio/speech`, model `vai-tts`), STT (`/audio/transcriptions`, model `vai-stt`) |

## Cài đặt

### Cách 1: Cài qua HACS (Custom repository)

1. Mở **HACS** trên giao diện Home Assistant.
2. Nhấn biểu tượng menu (⋮) ở góc trên bên phải → chọn **Custom repositories**.
3. Nhập đường dẫn repository: `https://github.com/TriTue2011/ha-viettel-ai` và chọn Category là **Integration**.
4. Nhấn **Add**, sau đó tìm **Viettel AI TTS & STT** và nhấn **Download**.
5. Khởi động lại Home Assistant.

### Cách 2: Cài thủ công

1. Sao chép thư mục `custom_components/viettel_ai` vào thư mục `<config>/custom_components/viettel_ai` của Home Assistant.
2. Khởi động lại Home Assistant.

## Thiết lập integration

1. Trong Home Assistant, vào **Cài đặt** → **Thiết bị & Dịch vụ** (*Settings* → *Devices & Services*).
2. Nhấn **Thêm tích hợp** (*Add Integration*) và tìm **Viettel AI**.
3. Nhập **ít nhất một** trong hai khoá sau (các ô nhập đều được ẩn ký tự để bảo mật):
   - **Token gói Trải nghiệm** (`token`): lấy tại [https://viettelai.vn/dashboard/token](https://viettelai.vn/dashboard/token).
   - **API key Model Hub** (`model_hub_api_key`): lấy trên cổng Viettel AI Model Hub.
4. Chọn **Chế độ chọn nguồn** (`source_mode`) và nhấn **Gửi** (*Submit*).
5. Khi lưu, integration sẽ tự kiểm tra từng khoá đã nhập bằng một lượt tổng hợp TTS ngắn (`"xin chào"`).

## Chế độ chọn nguồn & tự động chuyển nguồn

Integration cung cấp 3 chế độ chọn nguồn:

| Giá trị | Ý nghĩa |
| --- | --- |
| `trai_nghiem_truoc` | **Mặc định khi cấu hình cả hai khoá.** Ưu tiên dùng **Gói Trải nghiệm**; khi gặp sự cố sẽ tự chuyển sang **Model Hub**. Nếu chỉ có một khoá, hệ thống tự chuẩn hoá về nguồn duy nhất đó. |
| `trai_nghiem` | Chỉ sử dụng **Gói Trải nghiệm** (yêu cầu có `token`). |
| `model_hub` | Chỉ sử dụng **Model Hub** (yêu cầu có `model_hub_api_key`). |

### Hành vi tự động chuyển nguồn (ở chế độ `trai_nghiem_truoc`)

- **Lỗi xác thực/quyền (HTTP 401/403)** hoặc **hết hạn mức/giới hạn/hết hạn (HTTP 402/429 hoặc mã/thông báo hết quota/hết hạn)**: tự động chuyển ngay sang **Model Hub** và cho nguồn **Gói Trải nghiệm** tạm nghỉ trong **1 giờ** (`3600` giây). Với lỗi xác thực/quyền, cả TTS và STT đều tạm nghỉ; với lỗi hết hạn mức, chỉ tác vụ gặp lỗi tạm nghỉ. Sau khi hết 1 giờ, lượt gọi tiếp theo sẽ tự thử lại **Gói Trải nghiệm** và quay về nếu thành công.
- **Lỗi mạng, hết thời gian chờ (timeout) hoặc lỗi API tạm thời khác**: chỉ chuyển sang **Model Hub** cho lượt gọi hiện tại, **không** đặt thời gian nghỉ cho **Gói Trải nghiệm**.

## Tuỳ chọn cấu hình (Options)

Nhấn **Cấu hình** (*Configure*) trên thẻ **Viettel AI** để cập nhật khoá API, chế độ chọn nguồn và thiết lập TTS mặc định. Khi lưu, integration **chỉ gọi kiểm tra TTS lại với các khoá mới thêm hoặc thay đổi** (khoá giữ nguyên không bị gọi lại).

| Tuỳ chọn | Khoá | Mặc định | Mô tả |
| --- | --- | --- | --- |
| Token gói Trải nghiệm | `token` | *(hiện tại)* | Để trống để xoá nếu vẫn còn API key Model Hub. |
| API key Model Hub | `model_hub_api_key` | *(hiện tại)* | Để trống để xoá nếu vẫn còn token gói Trải nghiệm. |
| Chế độ chọn nguồn | `source_mode` | `trai_nghiem_truoc` | `trai_nghiem_truoc`, `trai_nghiem`, hoặc `model_hub`. |
| Giọng đọc mặc định | `voice` | `hn-quynhanh` | Mã giọng tiếng Việt sử dụng khi lệnh gọi TTS không truyền `voice`. |
| Tốc độ đọc | `speed` | `1.0` | Hệ số tốc độ từ `0.8` đến `1.2` (bước `0.1`). |
| Định dạng âm thanh | `format` | `mp3` | Hỗ trợ `mp3` hoặc `wav`. |
| Tắt bộ lọc âm thanh | `without_filter` | `false` | Bật nếu muốn bỏ qua bộ lọc hậu xử lý của Viettel AI (chỉ áp dụng cho gói Trải nghiệm). |

## Cảm biến theo dõi nguồn API

Integration tạo hai cảm biến để theo dõi nguồn vừa xử lý thành công gần nhất và trạng thái lỗi:

- `sensor.viettel_ai_nguon_tts` — nguồn TTS đang sử dụng
- `sensor.viettel_ai_nguon_stt` — nguồn STT đang sử dụng

Mỗi cảm biến có các thuộc tính (`extra_state_attributes`):

| Thuộc tính | Ý nghĩa |
| --- | --- |
| `che_do` | Chế độ nguồn hiện tại (`trai_nghiem_truoc`, `trai_nghiem`, `model_hub`). |
| `loi_trai_nghiem` | Thông báo lỗi gần nhất từ gói Trải nghiệm (nếu có). |
| `loi_model_hub` | Thông báo lỗi gần nhất từ Model Hub (nếu có). |
| `trai_nghiem_dang_nghi` | `true` nếu gói Trải nghiệm đang trong thời gian tạm nghỉ 1 giờ. |
| `nguon_kha_dung` | Danh sách các nguồn đã được cấu hình khoá. |

> **Cam kết bảo mật:** Trạng thái và thuộc tính của cảm biến **không bao giờ chứa** token gói Trải nghiệm hay API key Model Hub. Mọi thông báo lỗi đều được che bí mật (`***` / `Bearer ***`) trước khi lưu hoặc ghi log.

## Sử dụng trong Assist pipeline

1. Vào **Cài đặt** → **Trợ lý giọng nói** (*Settings* → *Voice assistants*).
2. Chỉnh sửa pipeline hiện có hoặc nhấn **Thêm trợ lý** (*Add assistant*).
3. Ở mục **Chuyển giọng nói thành văn bản (STT)** (*Speech-to-text*), chọn **Viettel AI** (ngôn ngữ `vi`).
4. Ở mục **Chuyển văn bản thành giọng nói (TTS)** (*Text-to-speech*), chọn **Viettel AI** (ngôn ngữ `vi`).
5. Lưu pipeline và sử dụng trên giao diện Assist hoặc thiết bị vệ tinh giọng nói.

## Ví dụ YAML gọi `tts.speak`

```yaml
action: tts.speak
target:
  entity_id: tts.viettel_ai
data:
  media_player_entity_id: media_player.loa_phong_khach
  message: "Xin chào! Hôm nay thời tiết rất đẹp."
  language: vi
  options:
    voice: hn-quynhanh
    speed: 1.0
    format: mp3
    without_filter: false
```

## Dịch vụ nhận dạng biển số xe (`viettel_ai.nhan_dang_bien_so`)

Integration đăng ký dịch vụ `viettel_ai.nhan_dang_bien_so` (có hỗ trợ trả về dữ liệu `supports_response`) sử dụng API ANPR của **Gói Trải nghiệm** (`/plate/detect_plate`).

- **Tham số đầu vào** (chỉ truyền một trong hai):
  - `camera_entity_id`: thực thể camera trong Home Assistant để chụp ảnh trực tiếp.
  - `duong_dan_anh`: đường dẫn tệp ảnh trên máy chủ (**chỉ chấp nhận tệp nằm trong thư mục được Home Assistant cho phép qua `allowlist_external_dirs`**).
  - `entry_id` *(tuỳ chọn)*: chỉ định config entry nếu bạn cấu hình nhiều tài khoản Viettel AI.
- **Kết quả trả về**: `{ bien_so, do_tin_cay, mo_ta }`.
- **Sự kiện được bắn ra**: `viettel_ai_bien_so` kèm dữ liệu kết quả nhận dạng để dùng trong automation.
- **Giới hạn**: dung lượng ảnh tối đa **20 MiB**, timeout **30 giây**.

> **Lưu ý chi phí / hạn mức:** Dịch vụ này **chỉ chạy theo yêu cầu** (khi được gọi từ automation, script hoặc người dùng). Integration **không** tự động quét camera định kỳ nhằm tránh tốn hạn mức API.

### Ví dụ gọi dịch vụ nhận dạng biển số

```yaml
action: viettel_ai.nhan_dang_bien_so
data:
  camera_entity_id: camera.cong_truoc
response_variable: ket_qua_bien_so
```

Hoặc từ tệp ảnh nằm trong thư mục được phép (`allowlist_external_dirs`):

```yaml
action: viettel_ai.nhan_dang_bien_so
data:
  duong_dan_anh: /config/www/snapshots/cong_truoc.jpg
response_variable: ket_qua_bien_so
```

### Ví dụ automation mở cổng tự động khi nhận dạng đúng biển số

```yaml
alias: Mở cổng khi xe gia đình về
trigger:
  - trigger: state
    entity_id: binary_sensor.cam_bien_xe_truoc_cong
    to: "on"
action:
  - action: viettel_ai.nhan_dang_bien_so
    data:
      camera_entity_id: camera.cong_truoc
    response_variable: ket_qua
  - condition: template
    value_template: >
      {{ ket_qua.bien_so in ['30A-12345', '51F-67890'] and (ket_qua.do_tin_cay | float(0)) >= 0.85 }}
  - action: cover.open_cover
    target:
      entity_id: cover.cong_chinh
```

## Danh sách 16 giọng đọc mặc định

Khi thiết lập, integration sẽ tự động làm mới danh sách giọng từ endpoint `/tts/voices` (nếu có token gói Trải nghiệm). Nếu không thể lấy danh sách từ máy chủ, integration sẽ sử dụng 16 giọng mặc định sau:

| Mã giọng | Tên hiển thị |
| --- | --- |
| `hn-quynhanh` | Quỳnh Anh — Nữ miền Bắc |
| `hcm-diemmy` | Diễm My — Nữ miền Nam |
| `hue-maingoc` | Mai Ngọc — Nữ miền Trung |
| `hn-phuongtrang` | Phương Trang — Nữ miền Bắc |
| `hn-thaochi` | Thảo Chi — Nữ miền Bắc |
| `hn-thanhha` | Thanh Hà — Nữ miền Bắc |
| `hcm-phuongly` | Phương Ly — Nữ miền Nam |
| `hcm-thuydung` | Thùy Dung — Nữ miền Nam |
| `hn-thanhtung` | Thanh Tùng — Nam miền Bắc |
| `hue-baoquoc` | Bảo Quốc — Nam miền Trung |
| `hcm-minhquan` | Minh Quân — Nam miền Nam |
| `hn-thanhphuong` | Thanh Phương — Nữ miền Bắc |
| `hn-namkhanh` | Nam Khánh — Nam miền Bắc |
| `hn-leyen` | Lê Yến — Nữ miền Bắc |
| `hn-tienquan` | Tiến Quân — Nam miền Bắc |
| `hcm-thuyduyen` | Thùy Duyên — Nữ miền Nam |

## Ghi chú kỹ thuật & bảo mật

- **Chia câu văn bản dài & nối âm thanh**: Với thông điệp vượt quá `TTS_MAX_CHARS = 500` ký tự, integration tự động chia theo ranh giới câu tự nhiên, gọi API tổng hợp từng đoạn và nối trực tiếp dữ liệu MP3 hoặc WAV trả về.
- **Thời gian chờ (timeout)**: TTS tối đa **30 giây**, STT tối đa **60 giây**, ANPR tối đa **30 giây**, làm mới danh sách giọng tối đa **10 giây**.
- **Giới hạn bộ đệm**: luồng âm thanh STT tối đa **25 MiB**; ảnh ANPR tối đa **20 MiB**.
- **Bảo mật khoá API**: token gói Trải nghiệm và API key Model Hub chỉ được lưu trong config entry của Home Assistant (ô nhập dạng mật khẩu), không ghi ra log, không xuất hiện trong thuộc tính cảm biến và không đính kèm trên URL. Giá trị `unique_id` chỉ là mã băm SHA-256 rút gọn 16 ký tự hex.
- **Giới hạn đường dẫn ảnh ANPR**: tham số `duong_dan_anh` chỉ đọc tệp thuộc các thư mục được khai báo trong `allowlist_external_dirs` của Home Assistant.

## Chạy kiểm thử

Từ thư mục gốc repository, chạy:

```bash
pytest
```
