#!/usr/bin/env bash
# Cài nhanh bộ Roblox Multi-Tab Auto-Rejoin trên Termux / Android / Cloud Phone
# Dùng: curl -sL https://raw.githubusercontent.com/minhmctv-cmd/roblox-multitab-rejoin/main/install.sh | bash

set -euo pipefail

REPO_RAW="https://raw.githubusercontent.com/minhmctv-cmd/roblox-multitab-rejoin/main"
INSTALL_DIR="${ROBLOX_REJOIN_DIR:-$HOME/roblox-multitab-rejoin}"

echo "=== Cài đặt Roblox Multi-Tab Auto-Rejoin ==="
echo "Thư mục cài đặt: $INSTALL_DIR"

if ! command -v curl >/dev/null 2>&1; then
    echo "[LỖI] Thiếu curl. Hãy chạy: pkg install -y curl"
    exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
    echo "[!] Chưa thấy python3. Nếu đang dùng Termux, hãy cài bằng lệnh:"
    echo "    pkg update -y && pkg install -y python"
    exit 1
fi

mkdir -p "$INSTALL_DIR/logs"

for file in roblox_rejoin.py setup_multitab.sh games_preset.json README.md; do
    echo "  -> Đang tải $file..."
    curl -fsSL "$REPO_RAW/$file" -o "$INSTALL_DIR/$file"
done

chmod +x "$INSTALL_DIR/roblox_rejoin.py" "$INSTALL_DIR/setup_multitab.sh"

# Tạo lệnh tắt trong $PREFIX/bin hoặc ~/.local/bin nếu có thể
BIN_DIR=""
if [ -n "${PREFIX:-}" ] && [ -d "$PREFIX/bin" ] && [ -w "$PREFIX/bin" ]; then
    BIN_DIR="$PREFIX/bin"
elif mkdir -p "$HOME/.local/bin" 2>/dev/null; then
    BIN_DIR="$HOME/.local/bin"
fi

if [ -n "$BIN_DIR" ]; then
    cat > "$BIN_DIR/roblox-rejoin" <<EOF
#!/usr/bin/env bash
exec python3 "$INSTALL_DIR/roblox_rejoin.py" "\$@"
EOF
    chmod +x "$BIN_DIR/roblox-rejoin"
    echo "[OK] Đã tạo lệnh tắt: roblox-rejoin"
fi

echo ""
echo "[HOÀN TẤT] Cài đặt thành công!"
echo "Các bước tiếp theo:"
echo "  1. Bật đa cửa sổ Freeform giống PC (nếu cần):  bash $INSTALL_DIR/setup_multitab.sh enable"
echo "  2. Mở trình chọn tab & chọn game:              python3 $INSTALL_DIR/roblox_rejoin.py setup"
echo "  3. Bật chạy ngầm 24/24:                        python3 $INSTALL_DIR/roblox_rejoin.py daemon"
