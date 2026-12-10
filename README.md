# Roblox Multi-Tab Auto-Rejoin (Android / Cloud Phone)

Công cụ Python nhẹ (chỉ dùng thư viện chuẩn Python 3, không cần cài thêm package bên ngoài) giúp theo dõi và tự động mở lại **nhiều tab Roblox cùng lúc** trên Cloud Phone / Android có Root (`su`), Shizuku (`rish`), hoặc ADB.

## Tính năng
- **Đa tab đồng thời (Multi-Tab):** Tự động quét tất cả các bản Roblox & bản clone khác package name (`com.roblox.client`, `com.roblox.clien1`, `com.roblox.client.vnggames`, ...) và theo dõi độc lập từng tab. Nếu tab nào bị văng/thoát app, chỉ tab đó được mở lại đúng game của nó.
- **Chọn game dễ dàng:** Tích hợp menu 16 game phổ biến (Blox Fruits, King Legacy, Fisch, Grow a Garden, Pet Simulator 99, Anime Defenders, Anime Vanguards, Sol's RNG, ...) hoặc dán thẳng link Roblox / link server VIP / Share link / Place ID.
- **Linh hoạt theo từng tab:** Có thể cho tất cả các tab vào chung 1 game/server VIP, hoặc gán **mỗi tab 1 game / 1 link VIP riêng**.
- **Đa cửa sổ giống máy tính (Freeform Multi-Window):** Hỗ trợ bật cờ Freeform chuẩn của Android (`setup_multitab.sh` hoặc `roblox_rejoin.py setup-freeform`), mở các tab với `--windowingMode 5` và tự chia lưới cửa sổ trên màn hình.
- **Chống crash loop & tối ưu RAM:** Tự giãn thời gian nghỉ nếu 1 tab crash liên tiếp, dọn tiến trình cũ trước khi mở lại, khởi chạy lệch nhịp (`stagger_delay`) tránh sập RAM hàng loạt.

> **Lưu ý về đa cửa sổ & HWID:** Công cụ sử dụng tính năng cửa sổ tự do (`Freeform` / `Multi-Window`) có sẵn của Android và hoạt động với các bản Roblox có package name khác nhau bạn đã cài sẵn trên máy. Công cụ không chứa tính năng clone APK hay giả mạo/đồng bộ HWID.

## Cài nhanh trên Termux (Cloud Phone có Root / Shizuku)

```bash
pkg update -y && pkg install -y python curl
curl -sL https://raw.githubusercontent.com/minhmctv-cmd/roblox-multitab-rejoin/main/install.sh | bash
```

## Hướng dẫn sử dụng

```bash
cd ~/roblox-multitab-rejoin

# 1. Kiểm tra quyền Root (su) / Shizuku và quét các bản Roblox đã cài
python3 roblox_rejoin.py check

# 2. (Tuỳ chọn) Bật chế độ Freeform đa cửa sổ giống PC cho Android
bash setup_multitab.sh enable
# Sau bước này nên Reboot Cloud Phone 1 lần nếu chưa từng bật Freeform

# 3. Cài đặt chọn tab & chọn game (hoặc chạy không tham số để mở menu)
python3 roblox_rejoin.py setup

# 4. Bật chạy ngầm 24/24
python3 roblox_rejoin.py daemon
```

### Các lệnh hay dùng
- `python3 roblox_rejoin.py` — Mở menu tương tác đầy đủ.
- `python3 roblox_rejoin.py games` — Đổi nhanh game / link VIP cho tất cả hoặc từng tab.
- `python3 roblox_rejoin.py launch-all` — Mở đồng loạt tất cả các tab và chia khung cửa sổ.
- `python3 roblox_rejoin.py tile` — Chia lại khung cửa sổ cho các tab đang mở.
- `python3 roblox_rejoin.py status` — Xem trạng thái trực tiếp của từng tab.
- `python3 roblox_rejoin.py logs -f` — Xem nhật ký theo thời gian thực.
- `python3 roblox_rejoin.py stop` — Dừng chạy ngầm.
