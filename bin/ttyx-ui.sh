# Shared terminal presentation. Bash 3.2, no external dependencies.
tx_reset= tx_bold= tx_mint= tx_pink= tx_violet= tx_muted= tx_warn= tx_error=
tx_interactive=false
tx_cols="${COLUMNS:-}"
if [[ -t 1 && "${TERM:-}" != dumb ]]; then
    tx_interactive=true
    if [[ -z "$tx_cols" ]]; then
        tx_cols=$(tput cols 2>/dev/null || printf '80')
    fi
    if [[ -z "${NO_COLOR:-}" ]]; then
        tx_reset=$'\033[0m'
        tx_bold=$'\033[1m'
        tx_mint=$'\033[38;5;49m'
        tx_pink=$'\033[38;5;212m'
        tx_violet=$'\033[38;5;141m'
        tx_muted=$'\033[38;5;245m'
        tx_warn=$'\033[38;5;215m'
        tx_error=$'\033[38;5;203m'
        # Light terminals need deeper accents than the default neon palette.
        case "${TTYX_THEME:-auto}:${COLORFGBG:-}" in
            light:*|auto:*';7'|auto:*';15')
                tx_mint=$'\033[38;5;30m'
                tx_pink=$'\033[38;5;125m'
                tx_violet=$'\033[38;5;97m'
                tx_muted=$'\033[38;5;241m'
                tx_warn=$'\033[38;5;130m'
                tx_error=$'\033[38;5;160m'
                ;;
        esac
    fi
fi
[[ "$tx_cols" =~ ^[1-9][0-9]*$ ]] || tx_cols=80

tx_header() {
    printf '\n  %s%s▰▰%s▰%s  %sttyx%s  %s/  %s%s\n' "$tx_bold" "$tx_mint" "$tx_pink" "$tx_reset" "$tx_bold" "$tx_reset" "$tx_muted" "$1" "$tx_reset"
}

tx_section() {
    printf '\n  %s%s%s  %s%s%s\n' "${3:-$tx_mint}" "$1" "$tx_reset" "$tx_bold" "$2" "$tx_reset"
}

tx_item() {
    local key="$1" desc="$2" tone="${3:-$tx_mint}"
    local pad=27
    if (( tx_cols < 82 )); then pad=25; fi
    if (( tx_cols >= pad + 5 + ${#desc} && ${#key} <= pad )); then
        printf '  %s%-*s%s  %s\n' "$tone" "$pad" "$key" "$tx_reset" "$desc"
    else
        printf '  %s%s%s\n    %s%s%s\n' "$tone" "$key" "$tx_reset" "$tx_muted" "$desc" "$tx_reset"
    fi
}

tx_logo() {
    if [[ "$tx_interactive" != true ]] || (( tx_cols < 68 )); then
        tx_header "INSTALL  ·  macOS"
        return
    fi
    local m="$tx_mint" p="$tx_pink" v="$tx_violet" r="$tx_reset"
    printf '\n'
    printf '  %s█████ █████ ██  ██ %s██  ██%s\n' "$m" "$p" "$r"
    printf '  %s  █     █    ████  %s ████ %s    %sTTYX%s  %s/  SETUP%s\n' "$m" "$p" "$r" "$tx_bold" "$r" "$tx_muted" "$r"
    printf '  %s  █     █     ██   %s  ██  %s    Terminal Session Manager for AI Agents\n' "$m" "$p" "$r"
    printf '  %s  █     █     ██   %s ████ %s    %smacOS  ·  %s%s\n' "$v" "$p" "$r" "$tx_muted" "$(uname -m)" "$r"
    printf '  %s  █     █     ██   %s██  ██%s\n' "$v" "$p" "$r"
}
