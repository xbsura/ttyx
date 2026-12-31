#!/usr/bin/env bash
# ttyx bootstrap for macOS and the system Bash 3.2.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
source "$SCRIPT_DIR/bin/ttyx-ui.sh"
CC_HOME="$HOME/.ttyx"
LEGACY_HOME="$HOME/.cc-term"
FORCE_INSTALL=false
verbose=false
extras=false
share_install=false
enable_completion=true
for arg in "$@"; do
    case "$arg" in
        -f|--force) FORCE_INSTALL=true ;;
        -v|--verbose) verbose=true ;;
        --extras) extras=true ;;
        --share-install) share_install=true ;;
        --no-completion) enable_completion=false ;;
        -h|--help)
            tx_header "SETUP"
            tx_item '--no-completion' 'Skip shell startup file changes'
            tx_item '--share-install' 'Report one anonymous completed install'
            tx_item '--extras' 'Add Vim, CLI utilities, imgcat and tmux plugins'
            tx_item '--verbose' 'Show dependency output'
            tx_item '--force' 'Check packages through Homebrew'
            exit 0 ;;
        *) printf 'Unknown install option: %s\n' "$arg" >&2; exit 2 ;;
    esac
done

phase=0
phase_name=Preflight
warnings=0
log=$(mktemp "${TMPDIR:-/tmp}/ttyx-install.XXXXXXXX")
finish() {
    local code=$?
    if (( code != 0 )); then
        printf '\n  %s×  %s failed%s\n' "$tx_error" "$phase_name" "$tx_reset" >&2
        if [[ -s "$log" ]]; then
            tail -n 6 "$log" >&2
            printf '  Log  %s\n' "$log" >&2
        else
            rm -f "$log"
        fi
    elif (( warnings > 0 )) && [[ -s "$log" ]]; then
        printf '  Log  %s\n' "$log"
    else
        rm -f "$log"
    fi
}
trap finish EXIT

progress() {
    if [[ "$tx_interactive" == true && -z "${NO_COLOR:-}" && "$verbose" == false ]]; then
        printf '\r\033[2K  %s%02d/05%s  %s…%s  %s' "$tx_violet" "$phase" "$tx_reset" "$tx_pink" "$tx_reset" "$1"
    elif [[ "$verbose" == true ]]; then
        printf '  ·  %s\n' "$1"
    fi
}
clear_progress() {
    if [[ "$tx_interactive" == true && -z "${NO_COLOR:-}" && "$verbose" == false ]]; then
        printf '\r\033[2K'
    fi
}
stage() {
    phase=$((phase+1))
    phase_name=$1
    progress "$1"
}
complete_stage() {
    clear_progress
    printf '  %s%02d/05%s  %s✓%s  ' "$tx_violet" "$phase" "$tx_reset" "$tx_mint" "$tx_reset"
    if (( tx_cols >= 31 + ${#1} )); then
        printf '%s%-17s%s  %s\n' "$tx_bold" "$phase_name" "$tx_reset" "$1"
    else
        printf '%s%s%s\n            %s\n' "$tx_bold" "$phase_name" "$tx_reset" "$1"
    fi
}
warn() {
    clear_progress
    warnings=$((warnings+1))
    printf '  %s!%s  %s\n' "$tx_warn" "$tx_reset" "$*" >&2
}
fail() {
    clear_progress
    printf '  %s!%s  %s\n' "$tx_error" "$tx_reset" "$*" >&2
    exit 1
}
run_step() {
    if [[ "$verbose" == true ]]; then
        "$@"
    else
        "$@" >> "$log" 2>&1
    fi
}

brew_run() {
    if [[ -f /opt/homebrew/bin/brew ]]; then
        arch -arm64 /opt/homebrew/bin/brew "$@"
    elif [[ -f /usr/local/bin/brew ]]; then
        /usr/local/bin/brew "$@"
    else
        brew "$@"
    fi
}

tx_logo
printf '\n'
stage "System"
[[ "$(uname -s)" == Darwin ]] || fail "ttyx requires macOS."
if [[ -e "$CC_HOME" || -L "$CC_HOME" ]]; then
    [[ -d "$CC_HOME" ]] || fail "~/.ttyx is not a directory."
    if [[ -d "$LEGACY_HOME" && ! "$LEGACY_HOME" -ef "$CC_HOME" ]]; then
        fail "Both ~/.ttyx and ~/.cc-term exist. No files were merged or replaced."
    fi
elif [[ -L "$LEGACY_HOME" ]]; then
    fail "The old location is a symbolic link. Resolve it before migrating."
fi

unset HOMEBREW_ASK
export HOMEBREW_NO_ASK=1
if ! command -v brew &>/dev/null && [[ ! -x /opt/homebrew/bin/brew && ! -x /usr/local/bin/brew ]]; then
    clear_progress
    printf '  Installing Homebrew. macOS may request administrator access.\n'
    brew_installer="$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
    if ! sudo -n -v 2>/dev/null; then sudo -v; fi
    NONINTERACTIVE=1 /bin/bash -c "$brew_installer"
    eval "$(brew_run shellenv bash)"
fi
BREW_PREFIX="$(brew_run --prefix)"
BREW_BIN="$BREW_PREFIX/bin"
export PATH="$BREW_BIN:$PATH"
complete_stage "macOS · Homebrew"

stage "Dependencies"
FORMULAE=(bash tmux ttyd qrencode)
if [[ "${extras:-false}" == true ]]; then
    FORMULAE+=(vim bat btop duf tig lazygit)
fi
present=0
added=0
for pkg in "${FORMULAE[@]}"; do
    if { [[ "$FORCE_INSTALL" == true ]] && brew_run list "$pkg" &>/dev/null; } ||
       { [[ "$FORCE_INSTALL" != true ]] && command -v "$pkg" &>/dev/null; }; then
        present=$((present+1))
        continue
    fi
    progress "Installing $pkg"
    if run_step brew_run install "$pkg"; then
        added=$((added+1))
    elif [[ "$pkg" == tmux || "$pkg" == ttyd ]]; then
        fail "Homebrew could not install $pkg. Retry with brew install $pkg."
    else
        warn "Optional package unavailable: $pkg"
    fi
done

find_brew_python() {
    local candidate
    for candidate in "$BREW_PREFIX/bin/python3" \
                     "$BREW_PREFIX"/opt/python@3.*/libexec/bin/python3 \
                     "$BREW_PREFIX"/bin/python3.[0-9]*; do
        [[ -x "$candidate" && "$candidate" != *-config ]] || continue
        if "$candidate" -c 'import ssl, sys, venv; sys.exit(sys.version_info < (3, 9))' >/dev/null 2>&1; then
            printf '%s\n' "$candidate"
            return 0
        fi
    done
    return 1
}

if ! BREW_PYTHON3="$(find_brew_python)"; then
    progress "Installing Python"
    run_step brew_run install python
    BREW_PYTHON3="$(find_brew_python)" || fail "Python 3.9+ is required. Try brew reinstall python."
fi
complete_stage "$present installed · $added added"

# 3.2 Create or migrate the isolated directory. Older tmux clients may still
# reference files and executables under the previous name.
stage "Workspace"
migration="~/.ttyx"
if [[ ! -d "$CC_HOME" && -d "$LEGACY_HOME" ]]; then
    [[ -x "$LEGACY_HOME/bin/ttyx" || -x "$LEGACY_HOME/bin/cc-term" ]] ||
        fail "Unrecognized ~/.cc-term directory. Nothing moved."
    mv "$LEGACY_HOME" "$CC_HOME"
    if ! ln -s "$CC_HOME" "$LEGACY_HOME"; then
        if [[ ! -e "$LEGACY_HOME" && ! -L "$LEGACY_HOME" ]]; then mv "$CC_HOME" "$LEGACY_HOME"; fi
        fail "Cannot create the compatibility link at ~/.cc-term."
    fi
    migration="~/.cc-term → ~/.ttyx"
fi
mkdir -p "$CC_HOME"/{bin,config,run,state}
chmod 700 "$CC_HOME" "$CC_HOME/run" "$CC_HOME/state"
CC_VENV="$CC_HOME/venv"
CC_PYTHON="$CC_VENV/bin/python"
if [[ ! -x "$CC_PYTHON" ]] || ! "$CC_PYTHON" -c 'import ssl, sys; sys.exit(sys.version_info < (3, 9))' >/dev/null 2>&1; then
    progress "Creating Python environment"
    run_step "$BREW_PYTHON3" -m venv "$CC_VENV"
fi
complete_stage "$migration · $("$CC_PYTHON" -V)"

stage "Remote access"
IMGCAT_PATH="$CC_HOME/bin/imgcat"
if [[ "$extras" == true && ! -f "$IMGCAT_PATH" && ( -d /Applications/iTerm.app || -d "$HOME/Applications/iTerm.app" ) ]]; then
    progress "Downloading imgcat"
    if run_step curl -fsSL --max-time 30 https://iterm2.com/utilities/imgcat -o "$IMGCAT_PATH.new"; then
        chmod +x "$IMGCAT_PATH.new"
        mv "$IMGCAT_PATH.new" "$IMGCAT_PATH"
    else
        warn "Optional iTerm2 image viewer unavailable."
    fi
fi
TPM_DIR="$CC_HOME/tmux/plugins/tpm"
if [[ "$extras" == true && ! -d "$TPM_DIR" ]]; then
    progress "Downloading tmux plugins"
    run_step git clone --depth 1 https://github.com/tmux-plugins/tpm "$TPM_DIR" ||
        warn "Plugin manager unavailable. Session commands will still work."
fi
if command -v qrencode >/dev/null 2>&1; then
    complete_stage "tmux · ttyd · QR codes"
else
    complete_stage "tmux · ttyd · links only"
fi

stage "Configuration"
# Update stock files only. Never overwrite local edits on upgrade.
config_file() {
    local name=$1 previous=$2
    local dest="$CC_HOME/config/$name" src="$SCRIPT_DIR/config/$name"
    local record="$CC_HOME/config/.$name.sha256" actual
    if [[ -e "$dest" || -L "$dest" ]]; then
        actual=$(shasum -a 256 "$dest" | awk '{print $1}')
        if [[ -L "$dest" ]] || { [[ "$actual" != "$previous" ]] &&
            [[ "$actual" != "$(cat "$record" 2>/dev/null || true)" ]] && ! cmp -s "$src" "$dest"; }; then
            cp "$src" "$dest.dist"
            warn "Kept custom $name. New defaults saved as $name.dist."
            return
        fi
    fi
    cp "$src" "$dest"
    shasum -a 256 "$src" | awk '{print $1}' > "$record"
}
install -m 644 "$SCRIPT_DIR/LICENSE" "$CC_HOME/LICENSE"
install -m 644 "$SCRIPT_DIR/config/completion.sh" "$CC_HOME/config/completion.sh"
config_file bash_profile 33e4f98131285f6efd66b12d6b434e95afea88ed38eff3baa125ae1a67342868
config_file tmux.conf e7b5eba687fb6db110a474b334121050587e41403a9084025171cf58ee63135e
config_file vimrc f46b7e79529a392a3176765455ab4f53385afff44060606ef561745360e5907a
for folder in remote ttyd homepage; do
    mkdir -p "$CC_HOME/config/$folder"
    cp "$SCRIPT_DIR/config/$folder/"*.html "$CC_HOME/config/$folder/"
done
cp "$SCRIPT_DIR/config/ttyd/ttyd.conf" "$CC_HOME/config/ttyd/"
for file in ttyx-ui.sh ttyx_ui.py ttyx_terminal.py ttyx_plan.py ttyx_auth.py ttyx_billing.py ttyx_access.py ttyx_metrics.py ttyx_links.py cc-theme.py \
            cc-tokens.py cc-remote-server.py cc-relay-server.py cc-proxy-server.py \
            cc-tunnel-client.py cc-tmate-manager.py cc-state-manager.py \
            cc-remote-status.sh _cc-term-core cc-term ttyx; do
    case "$file" in
        ttyx|cc-term|_cc-term-core|cc-remote-status.sh) perms=755 ;;
        *) perms=644 ;;
    esac
    install -m "$perms" "$SCRIPT_DIR/bin/$file" "$CC_HOME/bin/$file.new"
    mv -f "$CC_HOME/bin/$file.new" "$CC_HOME/bin/$file"
done
if [[ "$extras" == true && -x "$TPM_DIR/bin/install_plugins" ]]; then
    progress "Checking tmux plugins"
    TMUX_PLUGIN_MANAGER_PATH="$CC_HOME/tmux/plugins" run_step "$TPM_DIR/bin/install_plugins" ||
        warn "Some tmux plugins could not be installed."
fi
launcher=ttyx
for name in ttyx cc-term; do
    link="$BREW_BIN/$name"
    target="$CC_HOME/bin/$name"
    if [[ -L "$link" && "$(readlink "$link")" == "$target" ]]; then
        continue
    elif [[ -L "$link" && "$(readlink "$link")" == "$LEGACY_HOME/bin/$name" ]]; then
        ln -sfn "$target" "$link"
    elif [[ -e "$link" || -L "$link" ]] || ! ln -s "$target" "$link"; then
        warn "Could not link $name. Kept the existing path at $link."
        if [[ "$name" == ttyx ]]; then launcher='~/.ttyx/bin/ttyx'; fi
    fi
done
run_step "$CC_HOME/bin/ttyx" -h
# Login Bash reads only the first available profile. Avoid shadowing .profile.
register_completion() {
    local file="$1" loader="$2"
    if [[ -f "$file" ]] && grep -Fqx "$loader" "$file"; then
        return 0
    fi
    if [[ ( -e "$file" && ! -f "$file" ) || ( -L "$file" && ! -e "$file" ) ]]; then
        warn "Skipped non-regular startup file: $file"
        return 1
    fi
    if ! (umask 077; printf '\n%s\n' "$loader" >> "$file"); then
        warn "Could not enable Tab completion in $file"
        return 1
    fi
}

completion_status="Shell · Vim · CLI"
if [[ "$enable_completion" == true ]]; then
    bash_login="$HOME/.bash_profile"
    for profile in "$HOME"/.bash_profile "$HOME"/.bash_login "$HOME"/.profile; do
        if [[ -f "$profile" && -r "$profile" ]]; then
            bash_login="$profile"
            break
        fi
    done
    bash_hook='if [ -n "${BASH_VERSION:-}" ] && [ -r "$HOME/.ttyx/config/completion.sh" ]; then . "$HOME/.ttyx/config/completion.sh"; fi # ttyx tab completion'
    zsh_hook='if [[ -r "$HOME/.ttyx/config/completion.sh" ]]; then source "$HOME/.ttyx/config/completion.sh"; fi # ttyx tab completion'
    completion_status="Tab completion · Bash + Zsh"
    register_completion "$bash_login" "$bash_hook" || completion_status="Check startup files"
    register_completion "$HOME/.bashrc" "$bash_hook" || completion_status="Check startup files"
    register_completion "${ZDOTDIR:-$HOME}/.zshrc" "$zsh_hook" || completion_status="Check startup files"
fi
complete_stage "$completion_status"
printf '\n  %s%s◆  TTYX READY%s  %s/  %ss%s\n' "$tx_bold" "$tx_mint" "$tx_reset" "$tx_muted" "$SECONDS" "$tx_reset"
if (( warnings > 0 )); then
    printf '  %sReview the warnings above (%s).%s\n' "$tx_warn" "$warnings" "$tx_reset"
fi
printf '\n'
tx_item "$launcher work" "Start or resume a session"
tx_item "$launcher work -r" "Scan the QR on your phone" "$tx_violet"
tx_item "$launcher work -r --read-only" "Watch without allowing input" "$tx_violet"
tx_item "$launcher -h" "Browse commands" "$tx_pink"
if [[ "$enable_completion" == true ]]; then
    printf '\n  %sTab completion in new shells · %sttyx %s<Tab>%s\n' "$tx_muted" "$tx_mint" "$tx_pink" "$tx_reset"
fi
printf '\n'

printf '\n  Hosted relay usage counts · ttyx stats off to opt out · ttyd.ink/docs#privacy\n'
if [[ "$share_install" == true && "${CC_PROXY_HOST:-ttyd.ink}" == ttyd.ink && ! -e "$CC_HOME/run/no-stats" ]]; then
    curl -fsS --max-time 3 -H 'Content-Type: application/json' --data '{"event":"install","source":"direct"}' \
        https://ttyd.ink/api/events >/dev/null 2>&1 || true
fi
