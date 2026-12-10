#!/usr/bin/env bash
# Cài đặt chế độ đa cửa sổ nổi (Freeform Multi-Window) giống máy tính cho Android / Cloud Phone
# Sử dụng thiết lập chuẩn có sẵn của Android (cần Root su, Shizuku rish, hoặc ADB).

set -u

ACTION="${1:-enable}"
shift || true

run_privileged() {
    local cmd="$1"
    if command -v su >/dev/null 2>&1; then
        if su -c "id" >/dev/null 2>&1; then
            su -c "$cmd"
            return $?
        elif su 0 sh -c "id" >/dev/null 2>&1; then
            su 0 sh -c "$cmd"
            return $?
        fi
    fi
    if command -v rish >/dev/null 2>&1 && rish -c "echo OK" >/dev/null 2>&1; then
        rish -c "$cmd"
        return $?
    fi
    if command -v adb >/dev/null 2>&1 && adb shell "echo OK" >/dev/null 2>&1; then
        adb shell "$cmd"
        return $?
    fi
    echo "[LỖI] Không tìm thấy quyền Root (su), Shizuku (rish) hoặc ADB." >&2
    return 1
}

detect_roblox_pkgs() {
    run_privileged "pm list packages" | awk -F: '/^package:/ {print $2}' | grep -iE '(^com\.roblox\.|roblox|rblx)' | sort -u
}

show_status() {
    run_privileged "
        printf 'enable_freeform_support=%s\n' \"\$(settings get global enable_freeform_support 2>/dev/null)\"
        printf 'force_resizable_activities(global)=%s\n' \"\$(settings get global force_resizable_activities 2>/dev/null)\"
        printf 'force_resizable_activities(secure)=%s\n' \"\$(settings get secure force_resizable_activities 2>/dev/null)\"
        printf 'enable_non_resizable_multi_window=%s\n' \"\$(settings get global enable_non_resizable_multi_window 2>/dev/null)\"
        wm size 2>/dev/null
    "
}

enable_freeform() {
    echo "=== Bật chế độ Freeform Multi-Window giống máy tính ==="
    run_privileged "
        settings put global enable_freeform_support 1
        settings put global force_resizable_activities 1
        settings put secure force_resizable_activities 1
        settings put global enable_non_resizable_multi_window 1
        settings put global development_enable_freeform_windows_support 1
    " || return 1

    local pkgs=()
    if [ "$#" -gt 0 ]; then
        pkgs=("$@")
    else
        while IFS= read -r pkg; do
            [ -n "$pkg" ] && pkgs+=("$pkg")
        done < <(detect_roblox_pkgs)
    fi

    if [ "${#pkgs[@]}" -gt 0 ]; then
        echo "Áp dụng FORCE_RESIZE_APP cho ${#pkgs[@]} package:"
        for pkg in "${pkgs[@]}"; do
            if [[ "$pkg" =~ ^[a-zA-Z0-9._]+$ ]]; then
                echo "  • $pkg"
                run_privileged "am compat enable FORCE_RESIZE_APP '$pkg' 2>/dev/null || true"
            fi
        done
    fi

    echo ""
    show_status
    echo ""
    echo "[OK] Đã bật xong cấu hình Freeform Multi-Window."
    echo "     Nếu chưa thấy khung cửa sổ nổi ngay, hãy Reboot (khởi động lại) Cloud Phone 1 lần."
}

disable_freeform() {
    echo "=== Tắt chế độ Freeform Multi-Window về mặc định ==="
    run_privileged "
        settings put global enable_freeform_support 0
        settings put global force_resizable_activities 0
        settings put secure force_resizable_activities 0
        settings put global enable_non_resizable_multi_window 0
        settings put global development_enable_freeform_windows_support 0
    " || return 1
    show_status
}

case "$ACTION" in
    enable) enable_freeform "$@" ;;
    disable) disable_freeform ;;
    status) show_status ;;
    *)
        echo "Cách dùng: $0 [enable|disable|status] [package1 package2 ...]"
        exit 1
        ;;
esac
