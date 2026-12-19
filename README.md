# Viettel AI TTS & STT cho Home Assistant

Custom component `viettel_ai` tích hợp dịch vụ **chuyển văn bản thành giọng nói (TTS)** và **nhận dạng giọng nói (STT)** tiếng Việt thông qua API [Viettel AI](https://viettelai.vn).

- Hỗ trợ mục tiêu **Home Assistant 2026.12.2** (tương thích ngược theo `hacs.json`).
- Tích hợp đầy đủ với **Assist pipeline** (cả STT và TTS).
- Không yêu cầu thư viện Python bên ngoài (`requirements: []`), sử dụng sẵn `aiohttp` của Home Assistant.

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

## Lấy token và thêm integration

1. Đăng nhập và lấy mã API token tại: [https://viettelai.vn/dashboard/token](https://viettelai.vn/dashboard/token).
2. Trong Home Assistant, vào **Cài đặt** → **Thiết bị & Dịch vụ** (*Settings* → *Devices & Services*).
3. Nhấn **Thêm tích hợp** (*Add Integration*) và tìm **Viettel AI**.
4. Dán mã token vào ô nhập (ô nhập được ẩn ký tự để bảo mật) và nhấn **Gửi** (*Submit*).
5. Khi lưu, integration sẽ tự kiểm tra token bằng một lượt tổng hợp TTS ngắn (`"xin chào"`). Nếu token hợp lệ và kết nối thành công, integration sẽ được thêm vào hệ thống.

## Tuỳ chọn cấu hình (Options)

Sau khi thêm integration, bạn có thể nhấn **Cấu hình** (*Configure*) trên thẻ **Viettel AI** để chỉnh các thiết lập mặc định cho TTS:

| Tuỳ chọn | Khoá | Mặc định | Mô tả |
| --- | --- | --- | --- |
| Giọng đọc mặc định | `voice` | `hn-quynhanh` | Mã giọng tiếng Việt sử dụng khi lệnh gọi TTS không truyền `voice`. |
| Tốc độ đọc | `speed` | `1.0` | Hệ số tốc độ từ `0.8` đến `1.2` (bước `0.1`). |
| Định dạng âm thanh | `format` | `mp3` | Hỗ trợ `mp3` hoặc `wav`. |
| Tắt bộ lọc âm thanh | `without_filter` | `false` | Bật nếu muốn bỏ qua bộ lọc hậu xử lý của Viettel AI. |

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

## Danh sách 16 giọng đọc mặc định

Khi thiết lập, integration sẽ tự động làm mới danh sách giọng từ endpoint `/tts/voices`. Nếu không thể lấy danh sách từ máy chủ, integration sẽ sử dụng 16 giọng mặc định sau:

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

## Ghi chú kỹ thuật

- **Chia câu văn bản dài & nối âm thanh**: Với thông điệp vượt quá `TTS_MAX_CHARS = 500` ký tự, integration tự động chia theo ranh giới câu tự nhiên, gọi API tổng hợp từng đoạn và nối trực tiếp dữ liệu MP3 hoặc WAV trả về.
- **Thời gian chờ (timeout)**: TTS tối đa **30 giây**, STT tối đa **60 giây** (làm mới danh sách giọng tối đa 10 giây).
- **Giới hạn luồng STT**: Bộ đệm âm thanh STT được giới hạn ở mức tối đa 25 MiB để tránh tiêu thụ bộ nhớ không kiểm soát.
- **Bảo mật token**: API token chỉ được lưu trong config entry của Home Assistant, không ghi ra log và không đính kèm trên URL.

## Chạy kiểm thử

Từ thư mục gốc repository, chạy:

```bash
pytest
```
