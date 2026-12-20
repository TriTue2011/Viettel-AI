# Viettel AI cho Home Assistant

Giọng đọc tiếng Việt (TTS hỗ trợ `vi`, `vi-VN`, trả luồng âm thanh), nhận dạng giọng nói (STT hỗ trợ `vi`, `vi-VN`), nhận dạng biển số xe (ANPR) và đọc chữ từ ảnh/giấy tờ (OCR qua `viettel_ai.doc_chu_tu_anh`) bằng [Viettel AI](https://viettelai.vn/) — dùng được cả **gói Trải nghiệm** (miễn phí) lẫn **Model Hub** (trả bằng credit), tự chuyển nguồn khi gói Trải nghiệm hết hạn mức.

[![Mở trong HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=TriTue2011&repository=Viettel-AI&category=integration)
[![Thêm tích hợp](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=viettel_ai)

## 1. Đăng ký và lấy khoá

1. Đăng ký tài khoản tại **https://viettelai.vn/** (đăng nhập bằng số điện thoại hoặc email).
2. **Token gói Trải nghiệm** (miễn phí, có hạn mức và ngày hết hạn): vào **https://viettelai.vn/dashboard/service**, kích hoạt các dịch vụ *Text To Speech*, *Speech To Text*, *ANPR* (biển số), rồi lấy token ở mục Token của trang quản lý.
3. **API key Model Hub** (không bắt buộc — dùng khi gói Trải nghiệm hết): vào **https://viettelai.vn/model-as-a-service/ui/**, mua gói (Basic là đủ cho gia đình), tạo API key.

Giữ token/API key bí mật. Tích hợp chỉ lưu chúng trong cấu hình Home Assistant, không ghi ra nhật ký.

## Hai nhóm khoá API được hỗ trợ

| Nhóm khoá | Khoá cấu hình | Địa chỉ gốc (Base URL) | Nơi lấy khoá | Dịch vụ hỗ trợ |
| --- | --- | --- | --- | --- |
| **Token gói Trải nghiệm** (`trai_nghiem`) | `trai_nghiem_keys` | `https://viettelai.vn` | Trang `dashboard/token` ([viettelai.vn/dashboard/token](https://viettelai.vn/dashboard/token)) | TTS (`/tts/speech_synthesis`), STT (`/asr/recognize`), danh sách giọng (`/tts/voices`), ANPR (`/plate/detect_plate`) |
| **API key Model Hub** (`model_hub`) | `model_hub_keys` | `https://viettelai.vn/model-as-a-service/v1` | Cổng `model-as-a-service` ([viettelai.vn/model-as-a-service/v1](https://viettelai.vn/model-as-a-service/v1)) | TTS (`/audio/speech`, model `vai-tts`), STT (`/audio/transcriptions`, model `vai-stt`), OCR giấy tờ (`/ocr`) |

Mỗi nhóm là một **danh sách nhiều khoá**. Mỗi khoá gồm:

- **Giá trị khoá** (được che dạng `abcd…wxyz` khi hiển thị lại).
- **Nhãn tuỳ chọn** để dễ nhận biết (ví dụ: «acc vợ», «acc 2»).
- **Trạng thái bật/tắt** để có thể tạm bỏ qua một khoá mà không cần xoá khỏi cấu hình.

## Cài đặt

> Nút **Thêm tích hợp** ở đầu trang mở thẳng màn hình thêm Viettel AI trên Home Assistant của bạn (sau khi đã cài và khởi động lại).


### Cách 1: Cài qua HACS (Custom repository)

1. Bấm nút **Mở trong HACS** ở đầu trang (nhanh nhất), hoặc mở **HACS** trên giao diện Home Assistant.
2. Nhấn biểu tượng menu (⋮) ở góc trên bên phải → chọn **Custom repositories**.
3. Nhập đường dẫn repository: `https://github.com/TriTue2011/Viettel-AI` và chọn Category là **Integration**.
4. Nhấn **Add**, sau đó tìm **Viettel AI** và nhấn **Download**.
5. Khởi động lại Home Assistant.

### Cách 2: Cài thủ công

1. Sao chép thư mục `custom_components/viettel_ai` vào thư mục `<config>/custom_components/viettel_ai` của Home Assistant.
2. Khởi động lại Home Assistant.

## Thiết lập integration (Config flow)

1. Trong Home Assistant, vào **Cài đặt** → **Thiết bị & Dịch vụ** (*Settings* → *Devices & Services*).
2. Nhấn **Thêm tích hợp** (*Add Integration*) và tìm **Viettel AI**.
3. **Bước 1 — Chọn loại khoá:** chọn **Token gói Trải nghiệm** hoặc **API key Model Hub**.
4. **Bước 2 — Nhập khoá & nhãn:** dán khoá vào ô mật khẩu và nhập nhãn tuỳ chọn (vd «acc vợ», «acc 2»). Khi gửi, integration tự kiểm tra khoá bằng một lượt tổng hợp TTS ngắn (`"xin chào"`). Khoá trùng sẽ bị từ chối.
5. **Bước 3 — Thêm khoá khác?:** xem lại danh sách khoá hiện tại (dạng che `abcd…wxyz`), bật tuỳ chọn thêm khoá khác nếu muốn nhập tiếp khoá cùng nhóm hoặc khác nhóm; nếu không, chọn **Chế độ chọn nguồn** (`source_mode`) và nhấn **Gửi** (*Submit*) để hoàn tất.

> **Bảo mật khoá:** Khoá chỉ được lưu trong config entry của Home Assistant, luôn hiển thị dạng che (`abcd…wxyz`) và không bao giờ xuất hiện trong log hay thuộc tính cảm biến.

## Chế độ chọn nguồn & cơ chế tự chuyển khoá

Integration cung cấp 3 chế độ chọn nguồn:

| Giá trị | Ý nghĩa |
| --- | --- |
| `trai_nghiem_truoc` | **Mặc định khi cấu hình cả hai nhóm.** Ưu tiên lần lượt các khoá đang bật trong **Gói Trải nghiệm**; khi hết khoá khả dụng hoặc đều lỗi sẽ tự chuyển sang lần lượt các khoá đang bật trong **Model Hub**. |
| `trai_nghiem` | Chỉ sử dụng danh sách khoá thuộc nhóm **Gói Trải nghiệm**. |
| `model_hub` | Chỉ sử dụng danh sách khoá thuộc nhóm **Model Hub**. |

### Thứ tự chọn khoá (chung cho TTS, STT, ANPR và OCR)

- Theo chế độ nguồn (`trai_nghiem_truoc` / `trai_nghiem` / `model_hub`), integration đi **lần lượt các khoá đang bật theo đúng thứ tự người dùng đã sắp xếp** trong từng nhóm.
- **ANPR** (`viettel_ai.nhan_dang_bien_so`) chỉ dùng các khoá đang bật thuộc nhóm **Gói Trải nghiệm** (vì Model Hub không cung cấp API nhận dạng biển số).
- **OCR** (`viettel_ai.doc_chu_tu_anh`) chỉ dùng các khoá đang bật thuộc nhóm **Model Hub** (vì sử dụng endpoint `/ocr` của Model Hub).
- Trong cùng một lượt gọi, hệ thống **không thử quá tổng số khoá** khả dụng.

### Thời gian nghỉ khi lỗi (lưu trong bộ nhớ, khởi động lại HA tự xoá)

| Loại lỗi | Hành vi xử lý & thời gian nghỉ |
| --- | --- |
| Lỗi xác thực / quyền (`401` / `403`) | Cho khoá nghỉ **1 giờ** (`3600` giây) cho **mọi tác vụ**, sau đó thử ngay khoá kế tiếp. |
| Lỗi `402` / hết hạn mức | Cho khoá nghỉ **1 giờ** (`3600` giây). Nếu hết hạn tài khoản/token thì nghỉ cho **mọi tác vụ**. |
| Lỗi giới hạn tốc độ (`429`) | Nghỉ theo giá trị header `Retry-After` (nếu có); nếu không có thì nghỉ **60 giây**. |
| Lỗi mạng / timeout / `500` | Thử ngay khoá kế tiếp trong lượt gọi đó, **không cho nghỉ lâu** (tối đa `60` giây). |
| Hết khoá khả dụng trong nhóm hiện tại | Ở chế độ `trai_nghiem_truoc`, tự chuyển sang nhóm kế tiếp. |
| Hết sạch mọi khoá | Trả lỗi rõ ràng dạng `Mọi khoá đều lỗi: ...` kèm nhãn và lý do từng khoá (**không chứa giá trị khoá**). |

## Quản lý trong Tuỳ chọn (Options)

Nhấn **Cấu hình** (*Configure*) trên thẻ **Viettel AI** để mở menu quản lý:

| Mục menu | Chức năng |
| --- | --- |
| **Thêm khoá** (`add_key`) | Chọn loại khoá, nhập khoá mới và nhãn tuỳ chọn. Chỉ khoá mới thêm được kiểm tra bằng một lượt TTS ngắn trước khi lưu; khoá trùng bị từ chối. |
| **Sửa nhãn / bật-tắt khoá** (`edit_key`) | Chọn khoá (hiển thị dạng che `abcd…wxyz`) để đổi nhãn gợi nhớ hoặc bật/tắt tạm thời mà không cần xoá. |
| **Đổi thứ tự khoá** (`reorder_keys`) | Chọn khoá và hướng di chuyển (**lên / xuống / lên đầu / xuống cuối**) trong cùng nhóm. Các khoá đang bật sẽ được thử từ trên xuống dưới. |
| **Xoá khoá** (`remove_key`) | Xoá vĩnh viễn một khoá khỏi cấu hình (phải giữ lại ít nhất một khoá). |
| **Cài đặt nguồn & TTS** (`settings`) | Cập nhật chế độ chọn nguồn và các thiết lập TTS mặc định bên dưới. |

### Cài đặt nguồn & TTS mặc định (`settings`)

| Tuỳ chọn | Khoá | Mặc định | Mô tả |
| --- | --- | --- | --- |
| Chế độ chọn nguồn | `source_mode` | `trai_nghiem_truoc` | `trai_nghiem_truoc`, `trai_nghiem`, hoặc `model_hub`. |
| Giọng đọc mặc định | `voice` | `hn-quynhanh` | Mã giọng tiếng Việt sử dụng khi lệnh gọi TTS không truyền `voice`. |
| Tốc độ đọc | `speed` | `1.0` | Hệ số tốc độ từ `0.8` đến `1.2` (bước `0.1`). |
| Định dạng âm thanh | `format` | `mp3` | Hỗ trợ `mp3` hoặc `wav`. |
| Tắt bộ lọc âm thanh | `without_filter` | `false` | Bật nếu muốn bỏ qua bộ lọc hậu xử lý của Viettel AI (chỉ áp dụng cho gói Trải nghiệm). |

## Di trú tự động từ phiên bản cũ (v1 → v2)

Integration sử dụng `VERSION = 2` cho config entry. Khi nâng cấp từ bản cũ (v1 — lưu một `token` và/hoặc một `model_hub_api_key`), Home Assistant sẽ **tự động di trú** sang định dạng danh sách khoá v2 (`trai_nghiem_keys`, `model_hub_keys`) mà bạn không cần xoá hay thiết lập lại từ đầu.

## Cảm biến theo dõi nguồn API & nút kiểm tra khoá

Integration tạo **6 cảm biến** và **1 nút bấm** để theo dõi nguồn vừa xử lý thành công gần nhất cùng trạng thái lỗi/nghỉ:

- `sensor.viettel_ai_nguon_tts` — nguồn TTS đang sử dụng
- `sensor.viettel_ai_nguon_stt` — nguồn STT đang sử dụng
- `sensor.viettel_ai_nguon_bien_so` — nguồn nhận dạng biển số (ANPR) đang sử dụng
- `sensor.viettel_ai_nguon_ocr` — nguồn đọc chữ từ ảnh (OCR) đang sử dụng
- `sensor.viettel_ai_so_khoa_dang_nghi` — tổng số khoá hiện đang trong thời gian tạm nghỉ
- `sensor.viettel_ai_loi_gan_nhat` — thông báo lỗi gần nhất (đã che bí mật)
- `button.viettel_ai_kiem_tra_khoa` — nút **Kiểm tra khoá** để kiểm tra lại toàn bộ khoá đang bật theo yêu cầu

Mỗi cảm biến nguồn có các thuộc tính (`extra_state_attributes`):

| Thuộc tính | Ý nghĩa |
| --- | --- |
| `che_do` | Chế độ nguồn hiện tại (`trai_nghiem_truoc`, `trai_nghiem`, `model_hub`). |
| `khoa_gan_nhat` | Nhãn/mã nhận diện dạng che của khoá vừa xử lý thành công gần nhất. |
| `so_khoa_dang_nghi` | Số lượng khoá hiện đang trong thời gian tạm nghỉ. |
| `khoa_dang_nghi` | Danh sách các khoá đang tạm nghỉ (kèm thông tin nhóm/nhãn, không chứa khoá). |
| `loi_theo_khoa` | Lý do lỗi gần nhất theo từng khoá (đã che bí mật). |
| `loi_trai_nghiem` | *(tương thích cũ)* Thông báo lỗi gần nhất từ gói Trải nghiệm (nếu có). |
| `loi_model_hub` | *(tương thích cũ)* Thông báo lỗi gần nhất từ Model Hub (nếu có). |
| `trai_nghiem_dang_nghi` | *(tương thích cũ)* `true` nếu gói Trải nghiệm đang trong thời gian tạm nghỉ. |
| `nguon_kha_dung` | *(tương thích cũ)* Danh sách các nguồn đã được cấu hình khoá khả dụng. |

> **Cam kết bảo mật:** Trạng thái và thuộc tính của cảm biến **không bao giờ chứa** token gói Trải nghiệm hay API key Model Hub. Mọi thông báo lỗi đều được che bí mật (`***` / `Bearer ***`) trước khi lưu hoặc ghi log.

## Reauth, Reconfigure, Chẩn đoán (Diagnostics) & Repairs

- **Xác thực lại (Reauth):** Khi toàn bộ khoá đã cấu hình đều bị từ chối xác thực (`401`/`403`), Home Assistant hiển thị thông báo yêu cầu xác thực lại để bạn thay khoá mới ngay trên thẻ tích hợp mà không mất thiết lập khác.
- **Cấu hình lại (Reconfigure):** Mở menu ba chấm (⋮) trên thẻ **Viettel AI** → **Cấu hình lại** để đổi chế độ nguồn (`source_mode`) hoặc thêm/thay khoá mà không cần xoá tích hợp.
- **Chẩn đoán (Diagnostics):** Chọn **Tải chẩn đoán** trên trang tích hợp để xuất tệp JSON phục vụ gỡ lỗi. Mọi token, API key và chuỗi bí mật đều được che (`REDACTED` / `abcd…wxyz`) trước khi xuất.
- **Sửa chữa (Repairs):**
  - Tự động tạo issue `all_keys_failed` khi **toàn bộ khoá đang bật** trong một nhóm (`Gói Trải nghiệm` hoặc `Model Hub`) cùng lỗi hoặc tạm nghỉ, và tự xoá khi nhóm hoạt động trở lại.
  - Chỉ tạo cảnh báo sắp hết hạn (`package_expiring`) khi API Viettel AI **thực sự trả về ngày hết hạn** (ngưỡng cảnh báo 14 ngày). Tích hợp **không đoán ngày** hết hạn; nếu API không cung cấp trường này, issue sẽ không được tạo (và sẽ tự xoá nếu không còn phù hợp).

## Sử dụng trong Assist pipeline

1. Vào **Cài đặt** → **Trợ lý giọng nói** (*Settings* → *Voice assistants*).
2. Chỉnh sửa pipeline hiện có hoặc nhấn **Thêm trợ lý** (*Add assistant*).
3. Ở mục **Chuyển giọng nói thành văn bản (STT)** (*Speech-to-text*), chọn **Viettel AI** (ngôn ngữ `vi` hoặc `vi-VN`).
4. Ở mục **Chuyển văn bản thành giọng nói (TTS)** (*Text-to-speech*), chọn **Viettel AI** (ngôn ngữ `vi` hoặc `vi-VN`).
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

Integration đăng ký dịch vụ `viettel_ai.nhan_dang_bien_so` (có hỗ trợ trả về dữ liệu `supports_response`) sử dụng API ANPR của **Gói Trải nghiệm** (`/plate/detect_plate`), tự động đi lần lượt các khoá Trải nghiệm đang bật.

- **Tham số đầu vào** (chỉ truyền một trong hai):
  - `camera_entity_id`: thực thể camera trong Home Assistant để chụp ảnh trực tiếp.
  - `duong_dan_anh`: đường dẫn tệp ảnh trên máy chủ (**chỉ chấp nhận tệp nằm trong thư mục được Home Assistant cho phép qua `allowlist_external_dirs`**).
  - `entry_id` *(tuỳ chọn)*: chỉ định config entry nếu bạn cấu hình nhiều tài khoản Viettel AI.
- **Kết quả trả về**: `{ bien_so, do_tin_cay, mo_ta }`.
- **Sự kiện được bắn ra**: `viettel_ai_bien_so` kèm dữ liệu kết quả nhận dạng để dùng trong automation.
- **Giới hạn**: dung lượng ảnh tối đa **20 MiB**, timeout **30 giây**.

> **Lưu ý chi phí / hạn mức:** Dịch vụ này **chỉ chạy theo yêu cầu** (khi được gọi từ automation, script hoặc người dùng). Integration **không** tự động quét camera định kỳ nhằm tránh tốn hạn mức API.

### Thử nhanh trên giao diện
**Công cụ nhà phát triển → Hành động** → chọn **Viettel AI: Nhận dạng biển số xe** → chọn camera → bấm **Thực hiện hành động**. Kết quả hiện ngay bên dưới, ví dụ:

```yaml
bien_so: 29A00003
do_tin_cay: 1
mo_ta: "orientation: NO_ROTATE, crop_image: False, detector_name: yoloV5, number: 29A00003"
```

> Ảnh phải thấy **cả xe lẫn biển số**. Ảnh chỉ có tấm biển (cắt sát) hoặc không có biển thì Viettel trả lỗi «Không nhận ra xe/biển số trong ảnh». Biển số trả về viết liền, không dấu gạch/chấm (`29A00003`).

### Dùng qua trợ lý AI (LLM)
Trợ lý hội thoại (Local OpenAI LLM, OpenAI, Gemini… có bật **Assist**) không gọi trực tiếp dịch vụ này được, nhưng gọi được **script đã chia sẻ cho Assist**. Tạo script:

```yaml
alias: Đọc biển số xe trước cổng
description: >-
  Chụp camera cổng và đọc biển số xe đang đứng trước cổng. Dùng khi được hỏi
  xe nào đang ở cổng, biển số xe trước cổng là gì.
sequence:
  - action: viettel_ai.nhan_dang_bien_so
    data:
      camera_entity_id: camera.cong_truoc
    response_variable: kq
  - stop: Đã đọc biển số
    response_variable: kq
mode: single
```

Rồi **Cài đặt → Trợ lý giọng nói → Chia sẻ** (Expose) → bật script này. Hỏi trợ lý «xe nào đang ở cổng?» là trợ lý tự chạy script và đọc kết quả. Phần *description* quyết định khi nào trợ lý gọi script — viết rõ việc nó làm.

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

## Dịch vụ đọc chữ từ ảnh và giấy tờ (`viettel_ai.doc_chu_tu_anh`)

Integration đăng ký dịch vụ `viettel_ai.doc_chu_tu_anh` (có hỗ trợ trả về dữ liệu `supports_response`) — **chỉ xử lý đọc chữ giấy tờ** qua endpoint `/ocr` của **Model Hub** (yêu cầu API key Model Hub), tự động đi lần lượt các khoá Model Hub đang bật và trả về `{ trang: [markdown...] }`.

- **Tham số đầu vào**:
  - `camera_entity_id`: thực thể camera trong Home Assistant để chụp ảnh trực tiếp.
  - `duong_dan_anh`: đường dẫn tệp ảnh trên máy chủ (**chỉ chấp nhận tệp nằm trong thư mục được Home Assistant cho phép qua `allowlist_external_dirs`**).
  - *(Chỉ truyền **một trong hai** tham số `camera_entity_id` hoặc `duong_dan_anh`.)*
  - `kieu` *(tuỳ chọn, mặc định `dang_kiem`)*: loại giấy tờ cần trích xuất.
  - `entry_id` *(tuỳ chọn)*: chỉ định config entry nếu bạn cấu hình nhiều tài khoản Viettel AI.

### Các kiểu (`kieu`) được hỗ trợ & định dạng trả về

| Giá trị `kieu` | Model / Endpoint phía Viettel AI | Kết quả trả về |
| --- | --- | --- |
| `dang_kiem` *(mặc định)* | `/ocr` (`car_inspection`) | `{ trang: [markdown...] }` |
| `dang_ky_xe` | `/ocr` (`car_registration`) | `{ trang: [markdown...] }` |
| `cccd` | `/ocr` (`id_card`) | `{ trang: [markdown...] }` |
| `ho_chieu` | `/ocr` (`passport`) | `{ trang: [markdown...] }` |
| `giay_phep_lai_xe` | `/ocr` (`driver_license`) | `{ trang: [markdown...] }` |
| `hoa_don` | `/ocr` (`invoice`) | `{ trang: [markdown...] }` |

### Giới hạn kỹ thuật

- **Dung lượng ảnh**: tối đa **8 MiB** khi gửi đi. Nếu Home Assistant có sẵn thư viện **Pillow**, tích hợp sẽ tự động thu nhỏ ảnh lớn (từ ảnh gốc tối đa 32 MiB) để vừa giới hạn.
- **Thời gian chờ (timeout)**: **60 giây**.
- **An toàn đường dẫn**: `duong_dan_anh` chỉ đọc tệp nằm trong `allowlist_external_dirs` của Home Assistant.

### Ví dụ YAML gọi `viettel_ai.doc_chu_tu_anh`

Đọc thông tin giấy tờ (ví dụ hoá đơn hoặc đăng kiểm) từ tệp ảnh trong thư mục được phép:

```yaml
action: viettel_ai.doc_chu_tu_anh
data:
  duong_dan_anh: /config/www/scans/hoa_don.jpg
  kieu: hoa_don
response_variable: ket_qua_giay_to
```

### Đọc chữ chung từ ảnh/camera

Vì `PaddleOCR-VL-1.5` chạy qua `/chat/completions` theo chuẩn OpenAI, hãy dùng **AI Task** (`ai_task.generate_data`) của tích hợp LLM chuẩn OpenAI có sẵn trên Home Assistant (ví dụ **Local OpenAI LLM**) với model `PaddleOCR-VL-1.5`:

```yaml
action: ai_task.generate_data
data:
  entity_id: ai_task.viettel_ocr   # AI Task cấu hình model PaddleOCR-VL-1.5
  task_name: doc_chu_anh
  instructions: "OCR:"
  attachments:
    - media_content_id: media-source://camera/camera.cong_truoc
      media_content_type: image/jpeg
response_variable: ket_qua_ocr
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
| `hn-leyen` | Lê Yến — Nữ miền Nam |
| `hn-tienquan` | Tiến Quân — Nam miền Bắc |
| `hcm-thuyduyen` | Thùy Duyên — Nữ miền Nam |

## Ghi chú kỹ thuật & bảo mật

- **Chia câu văn bản dài & nối âm thanh**: Với thông điệp vượt quá `TTS_MAX_CHARS = 500` ký tự, integration tự động chia theo ranh giới câu tự nhiên, gọi API tổng hợp từng đoạn và nối trực tiếp dữ liệu MP3 hoặc WAV trả về.
- **Thời gian chờ (timeout)**: TTS tối đa **30 giây**, STT tối đa **60 giây**, ANPR tối đa **30 giây**, OCR tối đa **60 giây**, làm mới danh sách giọng tối đa **10 giây**.
- **Giới hạn bộ đệm**: luồng âm thanh STT tối đa **25 MiB**; ảnh ANPR tối đa **20 MiB**; ảnh OCR gửi đi tối đa **8 MiB** (tự thu nhỏ bằng Pillow nếu có sẵn, giới hạn ảnh gốc 32 MiB).
- **Bảo mật khoá API**: token gói Trải nghiệm và API key Model Hub chỉ được lưu trong config entry của Home Assistant (ô nhập dạng mật khẩu), chỉ hiển thị dạng che (`abcd…wxyz`), không ghi ra log, không xuất hiện trong thuộc tính cảm biến và không đính kèm trên URL. Giá trị `unique_id` chỉ là mã băm SHA-256 rút gọn 16 ký tự hex.
- **Giới hạn đường dẫn ảnh ANPR & OCR**: tham số `duong_dan_anh` chỉ đọc tệp thuộc các thư mục được khai báo trong `allowlist_external_dirs` của Home Assistant.

## Chạy kiểm thử

Từ thư mục gốc repository, chạy:

```bash
pytest
```

## Trợ lý hội thoại và AI Task (dùng tích hợp Local OpenAI LLM)

Model Hub của Viettel theo chuẩn OpenAI, nên phần trợ lý hội thoại và AI Task dùng tích hợp có sẵn [Local OpenAI LLM](https://github.com/luuquangvu/hass_local_openai_llm) (cài qua HACS):

1. Thêm tích hợp **Local OpenAI LLM**: Base URL `https://viettelai.vn/model-as-a-service/v1`, API key = API key Model Hub.
2. **Add conversation agent** (trợ lý điều khiển nhà):
   - Model **VAI-1.3** — chủ máy xác nhận ngày **19/12/2026** rằng Viettel **đã gắn sẵn MCP** phía máy chủ vào mô hình **VAI-1.3** gồm:
     - `vptwd_mcp` — tra cứu văn bản Đảng
     - `vn_legal_rag` — tra cứu luật Việt Nam
     - `ocr_mcp` — đọc/OCR tài liệu
     
     Vì vậy khi hỏi về luật, nghị quyết hoặc văn bản, mô hình sẽ **tự tra cứu được**, **không cần cấu hình MCP trong Home Assistant**.
   - Khi Home Assistant cũng gửi công cụ điều khiển nhà (`tools`), nếu mô hình trả lời thẳng bằng văn bản (thay vì gọi tool) thì câu trả lời đó vẫn được giữ nguyên.
   - LLM API: **Assist**; Temperature **~0,3** (1,0 dễ trả lời lan man, gọi nhầm thiết bị).
   - Prompt tiếng Việt, ví dụ: «Bạn là trợ lý giọng nói của ngôi nhà. Trả lời ngắn gọn bằng tiếng Việt, không dùng ký hiệu. Khi được nhờ điều khiển thiết bị thì gọi công cụ của Home Assistant.»
   - Nếu nói «bật đèn phòng khách» mà chỉ nhận câu trả lời chữ: tắt *parallel tool calls* rồi thử lại; vẫn không được thì đổi model sang Qwen3 bản lớn.
3. **Add AI task** cho văn bản: model VAI-1.3, Temperature ~0,7, **bỏ tích «Generate images»** (Viettel không có mô hình tạo ảnh), bỏ «Support attachments» (VAI-1.3 không đọc ảnh).
4. **Add AI task** cho camera: model **Qwen3-VL-32B-Instruct-FP8** (đọc được ảnh), bật «Support attachments», **bỏ tích «Generate images»**, Temperature **~0,3**.

   ```yaml
   action: ai_task.generate_data
   data:
     entity_id: ai_task.camera   # kiểm tên thật trong danh sách thực thể
     task_name: xem cổng
     instructions: "Mô tả ngắn bằng tiếng Việt: có người hay xe trước cổng không?"
     attachments:
       - media_content_id: media-source://camera/camera.cong_truoc
         media_content_type: image/jpeg
   ```
5. **Add AI task** đọc chữ (OCR) từ ảnh: model **PaddleOCR-VL-1.5** (nhanh, ~1 giây), bật «Support attachments», bỏ «Generate images». Gọi `ai_task.generate_data` với `instructions: "OCR:"` và ảnh đính kèm.
6. Đo thật trên Model Hub ngày 19/12/2026:
   | Loại | Mô hình | Kết quả |
   |---|---|---|
   | Multimodal | Qwen3-VL-32B-Instruct-FP8 | Tả đúng ảnh, đọc đúng biển số, ~6 giây |
   | Multimodal | Qwen3-VL-8B-Instruct-FP8 | Quá 120 giây không trả lời — không nên dùng |
   | OCR | PaddleOCR-VL-1.5 (qua chat) | Đọc đúng `29A-000.03`, 0,7 giây |
   | OCR | surya-ocr-2 (`/ocr`) | Lỗi phía Viettel («OCR is not supported…») |
   | Embedding | vai/VT-Embed-1B-v2, Qwen3-Embedding-4B | Chạy tốt, 0,4 giây |
   | Rerank | Qwen/Qwen3-Reranker-4B | Chạy tốt, xếp hạng đúng |
   | Rerank | BAAI/bge-reranker-v2-m3 | Lỗi phía Viettel (HTTP 500) |
   | Biển số (gói Trải nghiệm, `viettel_ai.nhan_dang_bien_so`) | ANPR | Đọc đúng `29A00003`, độ tin cậy 1,0, ~4 giây; ảnh phải thấy cả xe lẫn biển số |

   Embedding và Rerank không có chỗ dùng trực tiếp trong Home Assistant; chúng dành cho ứng dụng tra cứu tài liệu riêng.

## Tự đánh giá chất lượng (`quality_scale`)

Bảng dưới là **tự đánh giá trung thực** theo các hạng Bronze / Silver / Gold / Platinum của Home Assistant cho bản `1.1.0` (đây là tích hợp tuỳ chỉnh, chưa phải chứng nhận chính thức từ Home Assistant Core):

### Hạng Bronze
- [x] `action-setup`: Đăng ký dịch vụ `nhan_dang_bien_so`, `doc_chu_tu_anh` kèm `services.yaml` và hỗ trợ `supports_response`.
- [x] `appropriate-polling`: Không quét camera/API nền định kỳ; chỉ gọi dịch vụ khi người dùng/automation yêu cầu.
- [x] `brands`: Có thư mục biểu tượng `custom_components/viettel_ai/brand/`.
- [x] `common-modules`: Tách rõ `api.py`, `audio.py`, `const.py`, `entity.py`, `providers.py`, `repairs.py`.
- [x] `config-flow`: Thiết lập và tuỳ chọn hoàn toàn qua giao diện (Config Flow & Options Flow), có di trú v1 → v2.
- [x] `dependency-transparency`: `requirements: []` trong `manifest.json` (dùng sẵn `aiohttp` của HA; Pillow tuỳ chọn để thu nhỏ ảnh OCR).
- [x] `docs-actions`, `docs-high-level-description`, `docs-installation-instructions`: Có mô tả đầy đủ trong README kèm ví dụ YAML.
- [ ] `docs-removal-instructions`: Chưa tách mục hướng dẫn gỡ bỏ cài đặt riêng trong README.
- [x] `entity-event-setup`: Đăng ký/huỷ dispatcher cập nhật trạng thái đúng vòng đời `async_added_to_hass`.
- [x] `entity-unique-id`: Tất cả thực thể có `unique_id` ổn định.
- [ ] `has-entity-name`: Đang trong quá trình đồng bộ — cần đảm bảo toàn bộ nền tảng đều dùng `_attr_has_entity_name = True` và `translation_key`.
- [ ] `runtime-data`: Hiện lưu runtime trong `hass.data[DOMAIN]` thay vì `entry.runtime_data`.
- [x] `test-before-configure`: Kiểm tra khoá bằng một yêu cầu TTS ngắn trước khi lưu cấu hình.
- [x] `test-before-setup`: Xử lý lỗi mạng/xác thực khi tải entry.
- [x] `unique-config-entry`: Ngăn trùng lặp cấu hình/khoá.

### Hạng Silver
- [x] `action-exceptions`: Báo lỗi rõ ràng qua `HomeAssistantError` / `ServiceValidationError` khi đầu vào hoặc API lỗi.
- [x] `config-entry-unloading`: Hỗ trợ unload và reload sạch sẽ kèm dọn dẹp listener và issue.
- [x] `docs-configuration-parameters`, `docs-installation-parameters`: Đã mô tả chi tiết chế độ nguồn, TTS, ANPR, OCR.
- [ ] `entity-unavailable`: Chưa đánh dấu `available = False` nhất quán cho mọi thực thể khi toàn bộ nguồn mất kết nối.
- [x] `integration-owner`: Khai báo `@TriTue2011` trong `manifest.json`.
- [ ] `log-when-unavailable`: Chưa ghi log một lần chuẩn hoá theo mẫu unavailable/restored cho mọi thực thể.
- [ ] `parallel-updates`: Chưa khai báo `PARALLEL_UPDATES` trên từng nền tảng thực thể.
- [x] `reauth-flow`: Hỗ trợ luồng xác thực lại (`reauth_confirm`) khi mọi khoá bị `401`/`403`.
- [ ] `test-coverage`: Có bộ kiểm thử `pytest`, nhưng chưa đo và đảm bảo ngưỡng coverage ≥ 95% trên toàn bộ nhánh.

### Hạng Gold
- [x] `devices`: Gom các thực thể dưới cùng thiết bị Viettel AI qua `entity.py`.
- [x] `diagnostics`: Xuất dữ liệu chẩn đoán đã che toàn bộ khoá và thông tin nhạy cảm.
- [ ] `discovery`: Không áp dụng (dịch vụ đám mây, không có thiết bị cục bộ tự phát hiện).
- [x] `docs-data-update`, `docs-examples`, `docs-known-limitations`, `docs-supported-functions`, `docs-troubleshooting`, `docs-use-cases`: Đã bổ sung hướng dẫn sử dụng, giới hạn dung lượng/timeout và kết quả đo thực tế ngày 19/12/2026.
- [ ] `docs-supported-devices`: Không quản lý thiết bị phần cứng cụ thể.
- [ ] `dynamic-devices`: Không áp dụng (một thiết bị dịch vụ cho mỗi config entry).
- [ ] `entity-category`: Cần rà soát gán `EntityCategory.DIAGNOSTIC` đầy đủ cho các cảm biến/nút chẩn đoán.
- [ ] `entity-device-class`: Phần lớn cảm biến là chuỗi trạng thái nguồn/lỗi nên chưa áp dụng `device_class` đặc thù.
- [ ] `entity-disabled-by-default`: Không tắt mặc định các cảm biến theo dõi nguồn.
- [x] `entity-translations`: Đã khai báo đầy đủ khoá dịch cho thực thể, dịch vụ và issues trong `strings.json`, `translations/en.json` và `translations/vi.json`.
- [ ] `exception-translations`: Chưa chuyển toàn bộ thông điệp ngoại lệ sang `translation_key`.
- [x] `icon-translations`: Đã có `icons.json` cho toàn bộ thực thể và dịch vụ.
- [x] `reconfiguration-flow`: Hỗ trợ `reconfigure` ngay trên thẻ tích hợp.
- [x] `repair-issues`: Tạo/xoá issue `all_keys_failed` và `package_expiring` (chỉ khi API trả ngày hết hạn thực).
- [ ] `stale-devices`: Không áp dụng.

### Hạng Platinum
- [x] `async-dependency`: Thuần bất đồng bộ, không chặn event loop (`requirements: []`).
- [x] `inject-websession`: Tái sử dụng `aiohttp` session của Home Assistant qua `async_get_clientsession`.
- [ ] `strict-typing`: Đã dùng type hints rộng rãi nhưng chưa bật kiểm tra `mypy --strict` bắt buộc trên toàn repository.

