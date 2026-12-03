# YouTube to TikTok 24/7 Monitor & Publisher (Bản Windows)

Ứng dụng tự động theo dõi các kênh YouTube 24/7 và chuyển video mới phát hiện sang tài khoản TikTok thông qua profile GenLogin. Hệ thống ưu tiên phát hiện tức thì qua WebSub (PubSubHubbub), tự động quét bù bằng YouTube Data API v3 và Atom RSS Feed, chống trùng lặp, bảo đảm an toàn dữ liệu và hỗ trợ cập nhật tự động ngay trong giao diện.

---

## 🌟 Tính năng nổi bật

1. **Phát hiện đa nguồn song song (Multi-Engine Detection)**:
   - **YouTube WebSub (Hub PubSubHubbub)**: Tín hiệu video mới tức thì (Fast Path) qua Google Hub.
   - **YouTube Data API v3**: Quét uploads playlist (`playlistItems.list`) để tra cứu kênh và quét bù khi khởi động hoặc định kỳ.
   - **Atom RSS Feed**: Nguồn dự phòng tự động khi API tạm gián đoạn hoặc vượt hạn mức (Quota).
2. **Kiến trúc 2 cổng bảo mật tuyệt đối (Dual-Port Architecture)**:
   - **Cổng Quản trị (127.0.0.1:8000)**: Chỉ lắng nghe trên loopback cục bộ, không bao giờ mở ra Internet. Toàn bộ thông tin kênh, database, video và khóa bí mật được bảo vệ 100%.
   - **Cổng WebSub Receiver (0.0.0.0:8001)**: Cổng cô lập dành riêng cho Cloudflare Quick Tunnel trỏ vào. Cổng này chỉ nhận xác thực WebSub và thông báo XML từ Google Hub; mọi truy cập trái phép khác đều bị chặn (HTTP 404).
3. **Không cần đăng nhập ứng dụng (Local-First)**:
   - Vào thẳng bảng điều khiển (Dashboard) trên máy tính mà không cần gõ mật khẩu quản trị.
4. **Cấu hình trực tiếp trên giao diện**:
   - Nhập YouTube Data API Key và URL Cloudflare Quick Tunnel ngay trong trang **Cài đặt**.
   - Dữ liệu được lưu trữ bền vững vào cơ sở dữ liệu SQLite (`system_settings`), không bắt buộc người dùng phải mở hay sửa file `.env`.
   - Khóa API được che mờ (mask), bảo vệ tuyệt đối không bị lộ trong log hoặc giao diện.
5. **Bộ cập nhật tự động trong ứng dụng (In-App Auto Updater)**:
   - Nút **"Kiểm tra cập nhật"** đọc phiên bản mới nhất từ GitHub Releases chính thức (`nson496/reup-ytb`).
   - Nút **"Tải & Cài đặt cập nhật"** tự động tải gói ZIP, kiểm tra mã kiểm tra toàn vẹn SHA-256, đóng ứng dụng an toàn, sao lưu bản cũ, thay thế file mới và tự khởi động lại.
   - **Cam kết an toàn dữ liệu**: Tuyệt đối không ghi đè `.env`, `data/app.db`, `data/storage/` hay cấu hình người dùng. Nếu có lỗi, ứng dụng tự động khôi phục bản cũ (Rollback).
6. **Tự động hóa TikTok qua GenLogin**:
   - Kết nối trực tiếp với GenLogin Local API (`127.0.0.1:55550`) và Chrome DevTools Protocol (CDP).
   - Tự động gắn profile, điều hướng tab upload, điền caption theo mẫu và đưa vào hàng chờ xác minh.
   - Chế độ **Dry-Run (Thử nghiệm an toàn)** bật mặc định giúp thử nghiệm tải và xử lý video mà không đăng thật lên kênh TikTok.

---

## 📥 Tải về và cài đặt trên Windows

### Cách 1: Cài ứng dụng Windows (Khuyên dùng)
1. Tải `ReupYtb-Setup-vX.X.X.exe` từ [GitHub Releases](https://github.com/nson496/reup-ytb/releases/latest).
2. Chạy bộ cài và mở **YouTube to TikTok 24/7** từ Desktop hoặc Start Menu.
3. Ứng dụng tự mở cửa sổ riêng, tự chọn cổng còn trống, khởi chạy backend và Cloudflare Tunnel ở nền. Lần đầu mở, app tải `cloudflared` và xác minh SHA-256; không cần tự cài Cloudflare hay mở trình duyệt tới localhost.
4. Đóng cửa sổ ứng dụng để dừng backend và tunnel. Cấu hình `.env`, cơ sở dữ liệu và video nằm cạnh ứng dụng và được giữ lại khi gỡ cài đặt.

### Cách 2: Tải bản Portable
1. Truy cập [GitHub Releases](https://github.com/nson496/reup-ytb/releases/latest).
2. Tải file `reup-ytb-windows-vX.X.X.zip` và file kiểm tra `SHA256SUMS.txt`.
3. Giải nén file ZIP vào một thư mục trên máy (ví dụ: `D:\ReupYTB` hoặc `C:\Apps\ReupYTB`).
4. Nhấp đúp `start_desktop.bat` để mở cửa sổ app. `start_windows.bat` vẫn có thể dùng để chạy giao diện trong trình duyệt.

### Cách 3: Chạy từ mã nguồn Git
Yêu cầu: Python 3.10+ đã cài trên Windows.
```powershell
# Clone mã nguồn
git clone https://github.com/nson496/reup-ytb.git
cd reup-ytb

# Cài đặt thư viện phụ thuộc
python -m pip install -r requirements.txt

# Khởi chạy ứng dụng
.\start_windows.bat
```

---

## 🌐 Hướng dẫn thiết lập Cloudflare Quick Tunnel cho WebSub

Google Hub yêu cầu một địa chỉ HTTPS công khai để gửi thông báo video mới về máy bạn. Bản cài Windows tự chạy Cloudflare Tunnel và cập nhật đăng ký WebSub. Các bước thủ công dưới đây chỉ dùng khi chạy từ mã nguồn hoặc bản web:

1. Tải công cụ **`cloudflared`** miễn phí từ Cloudflare (nếu chưa có):
   ```powershell
   winget install Cloudflare.cloudflared
   ```
2. Mở một cửa sổ PowerShell hoặc CMD mới và chạy lệnh trỏ vào **cổng 8001**:
   ```cmd
   cloudflared tunnel --url http://127.0.0.1:8001
   ```
3. Cloudflare sẽ cấp cho bạn một đường dẫn tạm thời, ví dụ:
   `https://random-words.trycloudflare.com`
4. Vào giao diện ứng dụng tại `http://127.0.0.1:8000` ➔ chọn tab **Cài đặt & Cập nhật**:
   - Dán link Cloudflare vào ô **"URL Cloudflare Quick Tunnel"**.
   - Bấm nút **"Kiểm tra kết nối"** (Hệ thống sẽ kiểm tra xem cổng 8001 có phản hồi tốt từ Internet hay không).
   - Bấm nút **"Lưu toàn bộ Cài đặt"**. Hệ thống sẽ tự động kích hoạt đăng ký lại WebSub cho tất cả các kênh đang theo dõi.

> **Lưu ý quan trọng**: Quick Tunnel miễn phí sẽ đổi URL khi bạn tắt và bật lại lệnh `cloudflared`. Khi đổi link, bạn chỉ cần dán link mới vào giao diện và bấm Lưu. Nếu muốn vận hành 24/7 cố định lâu dài, bạn có thể thiết lập Cloudflare Named Tunnel với tên miền riêng (ví dụ `https://webhook.yourdomain.com`).

---

## 👤 Hướng dẫn kết nối GenLogin để đăng TikTok

1. Tải và cài đặt ứng dụng [GenLogin](https://genlogin.com/) trên cùng máy tính Windows chạy ứng dụng này.
2. Mở GenLogin, tạo một Browser Profile và đăng nhập sẵn tài khoản TikTok của bạn trên profile đó.
3. Trong giao diện ứng dụng:
   - Trên Dashboard: Bấm **"Tìm profile GenLogin"** để hệ thống quét các profile đang có trên máy bạn.
   - Khi thêm hoặc chỉnh sửa kênh YouTube: Nhập Profile ID tương ứng vào ô cấu hình profile.
   - Mỗi video sau khi tải về sẽ được tự động đưa vào profile GenLogin tương ứng để chuyển lên TikTok.

---

## 🎬 Quản lý Video và Chế độ Thử nghiệm (Dry-Run)

- **Dry-Run Mode**: Ứng dụng luôn kích hoạt chế độ thử nghiệm an toàn khi khởi động. Video vẫn được tải về máy và kiểm tra toàn vẹn, nhưng bước đăng lên TikTok sẽ được mô phỏng an toàn.
- **Tắt Dry-Run**: Khi bạn đã kiểm tra kỹ lưỡng và sẵn sàng đăng thật, hãy vào tab **Cài đặt & Cập nhật**, bỏ tích chọn *Bật Chế độ Thử nghiệm (Dry-Run Mode)* và bấm Lưu.

---

## 🔄 Cập nhật phiên bản mới (In-App Updater)

Bạn không cần tải lại file ZIP thủ công khi có phiên bản mới:
1. Mở giao diện ➔ vào tab **Cài đặt & Cập nhật**.
2. Cuộn đến mục **Cập nhật phiên bản ứng dụng** ➔ Bấm **"Kiểm tra bản cập nhật"**.
3. Nếu có phiên bản mới, hệ thống sẽ hiển thị số hiệu phiên bản, ghi chú phát hành, kích thước file và mã băm SHA-256.
4. Bấm **"Tải & Cài đặt cập nhật ngay"**:
   - Hệ thống tự động tải file cập nhật vào thư mục tạm.
   - Kiểm tra mã băm SHA-256 bảo đảm file không bị can thiệp.
   - Tạo bản sao lưu an toàn của phiên bản cũ.
   - Đóng ứng dụng và giải nén file mới (giữ nguyên database và video đã tải).
   - Tự động khởi động lại ứng dụng.

---

## 🗑️ Cách gỡ cài đặt

Ứng dụng hoạt động theo cơ chế Portable cục bộ (Local-First), không can thiệp sâu vào Registry hệ thống:
1. Đóng cửa sổ `start_windows.bat`.
2. Xóa toàn bộ thư mục chứa ứng dụng.
3. Nếu muốn lưu lại các video đã tải hoặc cơ sở dữ liệu kênh, hãy sao chép thư mục `data/` trước khi xóa.

---

## ⚖️ Bản quyền & Trách nhiệm nội dung

Người dùng chịu hoàn toàn trách nhiệm pháp lý đối với nội dung video tải về và phân phối lên TikTok. Khi thêm kênh vào ứng dụng, bạn bắt buộc phải xác nhận có đầy đủ quyền sở hữu hoặc quyền phân phối hợp pháp đối với nội dung của kênh đó.
