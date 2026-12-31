# Tab completion for ttyx and cc-term. Shared by Bash 3.2 and Zsh.
# Only inspect words before the cursor. Never evaluate input as shell code.
case $- in *i*) ;; *) return 0 ;; esac

_ttyx_candidates() {
    local mode=root expect='' word name seen=' '
    local -a flags
    _ttyx_items=()
    _ttyx_kind=words

    while (( $# )); do
        word=$1
        shift
        if [[ -n "$expect" ]]; then
            expect=''
            continue
        fi
        case "$mode" in
            delete|terminals|devices|refresh) return 0 ;;
            tokens)
                case "$word" in
                    --days) expect=days ;;
                    --json) ;;
                    *) return 0 ;;
                esac ;;
            server)
                case "$word" in
                    --port|--token) expect=value ;;
                    *) [[ "$word" == -b ]] || return 0 ;;
                esac ;;
            *)
                if [[ "$mode" == root ]]; then
                    case "$word" in
                        devices) mode=devices; continue ;;
                        stats) mode=stats; continue ;;
                        terminals) mode=terminals; continue ;;
                        token|tokens|--tokens) mode=tokens; continue ;;
                        -f) mode=refresh; continue ;;
                        -server) mode=server; continue ;;
                        -delete|delete) mode=delete; continue ;;
                        -new) mode=new; continue ;;
                        login|logout|whoami|plan|billing|upgrade|ls|-ls|save|show|recover|update|--update|-h|-hh|--help) return 0 ;;
                    esac
                fi
                case "$word" in
                    --terminal) expect=terminal ;;
                    -u|-p) expect=value ;;
                    -r|-q|-s|--read-only|--writable) [[ "$mode" != root ]] || mode=session ;;
                    --)
                        if (( $# == 0 )); then _ttyx_kind=command; else _ttyx_kind=files; fi
                        return 0 ;;
                    *) mode=named; continue ;;
                esac ;;
        esac
        seen="$seen$word "
    done

    case "$expect" in
        terminal) _ttyx_items=(auto iterm2 terminal ghostty wezterm kitty alacritty); return 0 ;;
        days) _ttyx_items=(1 7 14 30 90); return 0 ;;
        value) return 0 ;;
    esac
    case "$mode" in
        root) flags=(terminals token stats save show recover login whoami logout devices plan upgrade billing ls
                       -ls -new -delete -r -f --terminal -server --update -h -hh --help) ;;
        devices) flags=(--revoke) ;;
        stats) flags=(on off) ;;
        terminals) flags=(-i --help) ;;
        tokens) flags=(--days --json --help) ;;
        server) flags=(--port --token -b)
                [[ "$seen" != ' ' ]] || flags+=(-stop) ;;
        session|named) flags=(-r -q -s -u -p --read-only --writable --terminal)
                       [[ "$mode" != named ]] || flags+=(--) ;;
        refresh) flags=(user) ;;
        new|delete) flags=() ;;
    esac
    for word in "${flags[@]}"; do
        [[ "$seen" == *" $word "* ]] || _ttyx_items+=("$word")
    done
    case "$mode" in
        root|session|delete|new|refresh)
            # Read the live session names, not history, URLs or credentials.
            while IFS= read -r name; do
                case "$name" in
                    ''|-*|*[!a-zA-Z0-9_-]*) continue ;;
                esac
                [[ "$mode" != refresh || "$name" != user ]] && _ttyx_items+=("$name")
            done < <(command tmux -L cc-term list-sessions -F '#{session_name}' 2>/dev/null)
            ;;
    esac
    return 0
}

if [[ -n "${ZSH_VERSION:-}" ]]; then
    _ttyx_zsh_complete() {
        emulate -L zsh
        local -a _ttyx_items
        local _ttyx_kind
        _ttyx_candidates "${words[@]:1:$((CURRENT-2))}"
        case "$_ttyx_kind" in
            command) _command_names ;;
            files) _files ;;
            words) (( ${#_ttyx_items} )) && compadd -- "${_ttyx_items[@]}" ;;
        esac
    }
    # Reuse the user's setup. Stock Zsh needs its native completion system.
    if ! typeset -f compdef >/dev/null; then
        autoload -Uz compinit
        if [[ -d "$HOME/.ttyx/run" ]]; then
            compinit -i -d "$HOME/.ttyx/run/zcompdump-$ZSH_VERSION"
        else
            compinit -i -D
        fi
    fi
    compdef _ttyx_zsh_complete ttyx cc-term
elif [[ -n "${BASH_VERSION:-}" ]]; then
    _ttyx_bash_complete() {
        local cur="${COMP_WORDS[COMP_CWORD]:-}" item _ttyx_kind
        local -a _ttyx_items
        COMPREPLY=()
        _ttyx_candidates "${COMP_WORDS[@]:1:$((COMP_CWORD-1))}"
        case "$_ttyx_kind" in
            command|files)
                local action=command
                [[ "$_ttyx_kind" != files ]] || action=file
                while IFS= read -r item; do
                    COMPREPLY+=("$item")
                done < <(compgen -A "$action" -- "$cur")
                ;;
            words)
                for item in "${_ttyx_items[@]}"; do
                    [[ "$item" != "$cur"* ]] || COMPREPLY+=("$item")
                done ;;
        esac
        return 0
    }
    complete -F _ttyx_bash_complete ttyx cc-term
fi
