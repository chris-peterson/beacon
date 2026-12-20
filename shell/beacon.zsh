# beacon zsh integration — draws this shell's beacon session in any terminal:
# the window title (mode glyph, project else cwd, task) and, while a mode is
# declared, a ribbon line above the prompt. Source from .zshrc:
#
#   source /path/to/beacon/shell/beacon.zsh
#
# A plain shell is its own beacon session, keyed on its terminal ($TTY). The
# `beacon` command writes that session's state; this file only reads it, at
# every prompt, and paints it with sequences every terminal understands. A
# Claude session in the same terminal is painted by the plugin instead (§6.5).

if [[ -n "${_BEACON_INSTALLED:-}" ]]; then
  return 0
fi

# The plugin script — used by the source-time `shell-init` read below. The
# user-facing `beacon` command on PATH is a wrapper `beacon install` writes to
# ~/.local/bin/beacon, NOT a shell alias: the SessionStart freshness hook
# (hooks/cli-freshness.sh) finds it with `command -v beacon` from a
# non-interactive shell, where an alias wouldn't be visible.
typeset -g _BEACON_SCRIPT="${0:A:h:h}/scripts/beacon"

# Source-time answers that need the plugin's own resolution: where state lives
# and how each mode draws (CMD-27). Asking python costs an interpreter startup
# in every new terminal, the largest single item in this file's budget, spent on
# values that change only with the plugin. So cache the block and regenerate it
# only when the script is newer; the steady state forks nothing for it.
#
# The cache is keyed by plugin root: two installs (the marketplace copy and a
# working tree) resolve different data dirs, and one shared file would hand an
# install the other's answer.
_beacon_cfg_dir="${XDG_CONFIG_HOME:-$HOME/.config}/beacon"
typeset -g _BEACON_INIT_CACHE="$_beacon_cfg_dir/shell-init${${0:A:h:h}//[^A-Za-z0-9]/_}.zsh"
if [[ ! -r "$_BEACON_INIT_CACHE" || "$_BEACON_SCRIPT" -nt "$_BEACON_INIT_CACHE" ]]; then
  mkdir -p "$_beacon_cfg_dir"
  if ! python3 "$_BEACON_SCRIPT" shell-init > "$_BEACON_INIT_CACHE"; then
    echo "beacon.zsh: failed to resolve source-time config via $_BEACON_SCRIPT" >&2
    rm -f "$_BEACON_INIT_CACHE"
    unset _beacon_cfg_dir
    return 1
  fi
fi
source "$_BEACON_INIT_CACHE"
unset _beacon_cfg_dir

# Every surface is painted by writing to the terminal device rather than to
# stdout, so nothing this file emits can land in a caller's captured output.
#
# Only an open attempt detects a missing controlling terminal; `-w` and `-c`
# both report success on the /dev/tty device node when opening it would fail.
if [[ -z "$TTY" ]] || ! { : > /dev/tty } 2>/dev/null; then
  echo "beacon.zsh: no terminal to paint" >&2
  return 1
fi

# This session's state files, `<state>/<hash>.<field>`. The hash is the
# plugin's session_hash() over the same seed, the terminal device, so a
# `beacon pause` typed here lands where this file reads. One fork, here, so the
# prompt path needs none.
if (( $+commands[shasum] )); then
  _beacon_sum=$(print -rn -- "$TTY" | shasum -a 1)
else
  _beacon_sum=$(print -rn -- "$TTY" | sha1sum)
fi
typeset -gr _BEACON_STATE="$_BEACON_STATE_DIR/${_beacon_sum[1,16]}"
unset _beacon_sum

# `zf_rm` only: the builtin rm, without shadowing the user's own.
zmodload -F zsh/files b:zf_rm

# A new shell is a new session, as a Claude session's start is (HOOK-08a): the
# system hands a terminal device to the next terminal once its last shell
# exits, so the bucket can hold what an earlier shell on this device declared.
# Unlike rm -f, zf_rm refuses an empty argument list, so only call it when the
# glob found something.
_beacon_stale=( $_BEACON_STATE.*(N) )
(( $#_beacon_stale )) && zf_rm -f -- $_beacon_stale
unset _beacon_stale

# Project markers (mirrors PROV-05 in docs/spec.md).
typeset -gra _BEACON_MARKERS=(
  .git package.json Cargo.toml pyproject.toml go.mod .hg pom.xml Gemfile
)

# These helpers answer through `_beacon_reply` rather than by printing: every
# `$(...)` on the prompt path forks a subshell.
typeset -g _beacon_reply=''

_beacon_project_root() {
  local dir="$PWD"
  while [[ "$dir" != "/" && -n "$dir" ]]; do
    # Stop at $HOME — markers there (stray package.json, dotfiles .git) don't
    # represent the user's "current project".
    [[ "$dir" == "$HOME" ]] && return 1
    for m in $_BEACON_MARKERS; do
      [[ -e "$dir/$m" ]] && { _beacon_reply="$dir"; return 0 }
    done
    dir="${dir:h}"
  done
  return 1
}

# The project's name (e.g. `beacon`) — the remote's repo basename, else the
# project root's own directory name. Empty when not in a recognized project, so
# the caller can tell "no project" from "a project called X"; the title floors
# that to the abbreviated cwd. Mirrors python's `_project_name_at`.
#
# The origin URL is memoized for the life of the shell: reading it costs a
# `git config` fork on a path that runs every prompt, and a repo's origin
# changes about once in its life — a `git remote set-url` shows up after the
# next `exec zsh`.
typeset -gA _BEACON_ORIGIN_URL

_beacon_project_name() {
  _beacon_project_root || { _beacon_reply=""; return }
  local root="$_beacon_reply"
  if (( ! ${+_BEACON_ORIGIN_URL[$root]} )); then
    local fresh=""
    if [[ -d "$root/.git" || -f "$root/.git" ]]; then
      fresh="$(git -C "$root" config --get remote.origin.url 2>/dev/null)"
    fi
    _BEACON_ORIGIN_URL[$root]="$fresh"
  fi
  local url="${_BEACON_ORIGIN_URL[$root]}"
  if [[ -n "$url" ]]; then
    local path="${url%/}"
    path="${path%.git}"
    _beacon_reply="${path:t}"
    return
  fi
  _beacon_reply="${root:t}"
}

# The state field's text, or empty. `$(<file)` is read by the shell itself,
# without a fork.
_beacon_read() {
  _beacon_reply=''
  [[ -r "$_BEACON_STATE.$1" ]] && _beacon_reply=$(<"$_BEACON_STATE.$1")
}

# The declared mode, as `_BEACON_MODES` keys it: `<mode>` or, when a writer
# other than the user set it and has a look of its own, `<mode>.<by>` (the
# sweep's park, STATE-16). Empty in the dev cycle. Its note beside it.
typeset -g _beacon_mode='' _beacon_mode_key='' _beacon_note=''

# The mode file is written by the plugin's write_mode as indented JSON with
# non-ASCII left unescaped, so two anchored matches read it; no jq on the
# prompt path. An unknown name reads as the dev cycle, as _mode_tuple does.
_beacon_read_mode() {
  local MATCH MBEGIN MEND
  local -a match mbegin mend
  _beacon_mode='' _beacon_mode_key='' _beacon_note=''
  _beacon_read mode
  local json=$_beacon_reply
  [[ -n "$json" && $json =~ '"name": "([^"]*)"' ]] || return
  local name=$match[1] by=''
  [[ -n "${_BEACON_MODES[$name.label]}" ]] || return
  _beacon_mode=$name
  _beacon_mode_key=$name
  [[ $json =~ '"by": "([^"]*)"' ]] && by=$match[1]
  [[ -n "$by" && -n "${_BEACON_MODES[$name.$by.label]}" ]] && _beacon_mode_key="$name.$by"
  if [[ $json =~ '"note": "(([^"\\]|\\.)*)"' ]]; then
    local note=$match[1]
    note=${note//\\n/ }
    note=${note//\\\"/\"}
    _beacon_note=${note//\\\\/\\}
  fi
}

# The last title sent, so a prompt that changed nothing emits nothing.
# Title (TITLE-01): the mode's glyph, the project (an override, else the one
# the cwd is in, else the abbreviated cwd, so it is never blank), and the task
# when one is set. OSC 0 sets the tab and the window title alike: iTerm2 reads
# OSC 2 as the window's alone, and every terminal takes 0.
#
# Sent at every prompt and every command, never gated on having changed: the
# title is the terminal's, and anything may have written it since (a prompt
# framework naming the running command, a program like Claude Code, its exit
# handing the pane back).
_beacon_title() {
  local glyph=${_BEACON_MODES[$_beacon_mode_key.glyph]:-}
  _beacon_read override.project
  local project=$_beacon_reply
  if [[ -z "$project" ]]; then
    _beacon_project_name
    project=${_beacon_reply:-${PWD/#$HOME/~}}
  fi
  _beacon_read override.task
  local title="${glyph:+$glyph }$project${_beacon_reply:+ · $_beacon_reply}"
  title=${title//[[:cntrl:]]/}
  printf '\e]0;%s\a' "$title" > /dev/tty
}

_beacon_precmd() {
  setopt localoptions noksharrays
  _beacon_last preexec_functions _beacon_preexec
  _beacon_read_mode
  _beacon_title
  _beacon_prompt_segment
  return 0
}

# Another hook that writes the title (oh-my-zsh's termsupport does, at both
# hooks) has to run before beacon's, or its title is the one left up. Each hook
# reorders the other's array, never its own while zsh is walking it.
_beacon_last() {
  local -a hooks=(${(P)1})
  [[ "${hooks[-1]}" == "$2" ]] && return 0
  set -A "$1" "${(@)hooks:#$2}" "$2"
}

# The mode segment (STATUS-09's ribbon, for a shell): while a mode is declared,
# the prompt ends with it, in the mode's band, naming it and its note:
# `<prompt> (⏸ paused · idle)`. A mode with no band (retro) gets it unfilled.
#
# It lives in PS1 rather than being printed, so whatever redraws the prompt
# (a clear, Ctrl+L, a resize) redraws it too. What was appended last is
# remembered and swapped out, so a theme that rebuilds PS1 every prompt just
# gets the segment put back on the end.
typeset -g _BEACON_PROMPT_SUFFIX=''

_beacon_prompt_segment() {
  local seg=''
  if [[ -n "$_beacon_mode" ]]; then
    local text="${_BEACON_MODES[$_beacon_mode_key.glyph]} ${_BEACON_MODES[$_beacon_mode_key.label]}"
    text+="${_beacon_note:+ · $_beacon_note}"
    text=${text//[[:cntrl:]]/}
    # The note is the user's text going into a prompt string: `%` is a prompt
    # escape, and under promptsubst `$`, backquote, and backslash are expanded,
    # so a note could otherwise run a command at every prompt.
    text=${text//\%/%%}
    if [[ -o promptsubst ]]; then
      text=${text//\\/\\\\}
      text=${text//\$/\\\$}
      text=${text//\`/\\\`}
    fi
    local band=${_BEACON_MODES[$_beacon_mode_key.band]:-}
    if [[ -n "$band" ]]; then
      seg="(%{"$'\e'"[48;2;${band}m"$'\e'"[38;2;${_BEACON_RIBBON_TEXT}m%} $text %{"$'\e'"[0m%}) "
    else
      seg="($text) "
    fi
  fi
  local n=${#_BEACON_PROMPT_SUFFIX}
  if (( n )) && [[ "${PS1[-n,-1]}" == "$_BEACON_PROMPT_SUFFIX" ]]; then
    PS1=${PS1[1,-n-1]}
  fi
  PS1="$PS1$seg"
  _BEACON_PROMPT_SUFFIX=$seg
}

# STATE-04 for a shell: a pause ends when the next command runs, as a Claude
# session's ends at its next prompt. `beacon` itself doesn't count, so the
# command that sets or reads the mode doesn't clear it. Removing the file is
# all the plugin's write_mode does to leave a mode.
_beacon_preexec() {
  setopt localoptions noksharrays
  _beacon_last precmd_functions _beacon_precmd
  if (( ${_BEACON_AUTO_RESUME[(Ie)$_beacon_mode]} )); then
    local -a words=(${(z)1})
    if [[ "${words[1]:t}" != beacon ]]; then
      zf_rm -f -- "$_BEACON_STATE.mode"
      _beacon_mode='' _beacon_mode_key='' _beacon_note=''
    fi
  fi
  _beacon_title
  return 0
}

autoload -Uz add-zsh-hook
add-zsh-hook precmd  _beacon_precmd
add-zsh-hook preexec _beacon_preexec

typeset -g _BEACON_INSTALLED=1
