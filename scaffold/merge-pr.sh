#!/bin/sh

set -eu

repo_root=$(CDPATH= cd "$(dirname "$0")/.." && pwd)

usage() {
  cat <<'EOF'
Usage: sh scripts/merge-pr.sh --pr N --subject "Subject line" --changes-file PATH [options]

Squash-merges a pull request with a contract-compliant commit message.

Generates the squash message via scripts/new-commit-message.sh, validates it
with scripts/check-commit-standards.sh, then squash merges and deletes the
branch. GitHub's auto-generated squash message never satisfies the commit
contract, so never merge through the web UI button.

Options:
  --pr N               Pull request number. Required.
  --subject TEXT       Squash commit subject line. Required.
  --changes-file PATH  File holding the changes:, rationale: and checks:
                       sections, headers and bullets included. Required.
  --agent TEXT         Agent trailer value. Default: ${AGENT_ID:-copilot}
  --role TEXT          role trailer value. Default: orchestrator
  --project TEXT       project trailer value. Default: canonical Project id in
                       records/SPEC.md, else main repo dir (worktree-safe)
  --artifacts TEXT     Optional comma-separated artifact ids (DEC-..., RSH-...).
  --help               Show this help.

Example:
  sh scripts/merge-pr.sh --pr 2 --subject "docs: add workflow" \
    --changes-file /tmp/sections.txt --agent claude --artifacts "RSH-20261229-001"
EOF
}

is_code_path() {
  case "$1" in
    docs/*|records/*) return 1 ;;
  esac
  case "$1" in
    *.c|*.h|*.cc|*.cpp|*.cxx|*.hpp|*.hh|*.m|*.mm|*.cs|*.go|*.java|*.kt|*.kts|\
    *.scala|*.swift|*.rs|*.zig|*.py|*.pyi|*.rb|*.php|*.pl|*.lua|*.dart|*.r|*.R|\
    *.jl|*.ex|*.exs|*.erl|*.hs|*.ml|*.clj|*.js|*.jsx|*.mjs|*.cjs|*.ts|*.tsx|\
    *.mts|*.cts|*.vue|*.svelte|*.astro|*.html|*.css|*.scss|*.sass|*.less|\
    *.sh|*.bash|*.zsh|*.fish|*.ps1|*.sql|*.gd|*.glsl|*.wgsl|*.hlsl) return 0 ;;
    *) return 1 ;;
  esac
}

warn_stale_records_for_pr() {
  pr_files=$1
  has_code=0
  has_records=0
  while IFS= read -r path; do
    [ -n "$path" ] || continue
    case "$path" in
      records/*) has_records=1 ;;
    esac
    if is_code_path "$path"; then
      has_code=1
    fi
  done <<EOF
$pr_files
EOF
  [ "$has_code" -eq 1 ] && [ "$has_records" -eq 0 ] || return 0
  git -C "$repo_root" rev-parse --verify HEAD >/dev/null 2>&1 || return 0

  now=$(date +%s)
  stale=""
  for doc in records/STATUS.md records/PLANS.md; do
    [ -f "$repo_root/$doc" ] || continue
    last_info=$(git -C "$repo_root" log -1 --format='%H %ct' -- "$doc" 2>/dev/null || true)
    [ -n "$last_info" ] || continue
    last_sha=${last_info%% *}
    last_ts=${last_info#* }
    behind=$(git -C "$repo_root" rev-list --count "$last_sha..HEAD" -- . ':!records/' 2>/dev/null || echo 0)
    age_days=$(( (now - last_ts) / 86400 ))
    [ "$age_days" -lt 0 ] && age_days=0
    if [ "$behind" -gt 5 ] || [ "$age_days" -gt 7 ]; then
      if [ "$behind" -gt 0 ]; then
        entry="$doc (${age_days}d, ${behind} commits behind)"
      else
        entry="$doc (${age_days}d old)"
      fi
      stale="${stale:+$stale; }$entry"
    fi
  done
  if [ -n "$stale" ]; then
    echo "repo-template note: PR #$pr changes code without records/ update; stale: $stale. Check if a milestone, plan, decision, or research finding should be recorded." >&2
  fi
}

pr=""
subject=""
changes_file=""
agent="${AGENT_ID:-copilot}"
role="orchestrator"
project=""
artifacts=""

while [ $# -gt 0 ]; do
  case "$1" in
    --pr) pr="$2"; shift 2 ;;
    --subject) subject="$2"; shift 2 ;;
    --changes-file) changes_file="$2"; shift 2 ;;
    --agent) agent="$2"; shift 2 ;;
    --role) role="$2"; shift 2 ;;
    --project) project="$2"; shift 2 ;;
    --artifacts) artifacts="$2"; shift 2 ;;
    --help) usage; exit 0 ;;
    *) echo "unknown option: $1" >&2; usage >&2; exit 1 ;;
  esac
done

[ -n "$pr" ] || { echo "missing --pr" >&2; exit 1; }
[ -n "$subject" ] || { echo "missing --subject" >&2; exit 1; }
[ -n "$changes_file" ] || { echo "missing --changes-file" >&2; exit 1; }
[ -f "$changes_file" ] || { echo "changes file not found: $changes_file" >&2; exit 1; }

# Resolve the target repo and pin the reviewed head BEFORE building the
# message, so there is no window where a new push gets silently merged.
target_repo=$(git -C "$repo_root" remote get-url origin | sed 's/^git@[^:]*://; s|^https\?://[^/]*/||; s/\.git$//')
pr_meta=$(gh pr view "$pr" --repo "$target_repo" --json headRefOid,files --jq '.headRefOid, (.files[]?.path)')
head_sha=$(printf '%s\n' "$pr_meta" | sed -n '1p')
pr_files=$(printf '%s\n' "$pr_meta" | sed -n '2,$p')
[ -n "$head_sha" ] || { echo "failed to read PR #$pr head SHA" >&2; exit 1; }

warn_stale_records_for_pr "$pr_files"

msg_file=$(mktemp -u)
trap 'rm -f "$msg_file"' EXIT

set -- --subject "$subject" --agent "$agent" --role "$role" --output "$msg_file"
if [ -n "$project" ]; then
  set -- "$@" --project "$project"
fi
if [ -n "$artifacts" ]; then
  set -- "$@" --artifacts "$artifacts"
fi
sh "$repo_root/scripts/new-commit-message.sh" "$@" >/dev/null

# Replace the skeleton's TODO sections, headers included, with the supplied
# file. Sections are read via getline, not awk -v, so backslashes survive.
awk '
  BEGIN { skip = 0 }
  /^changes:$/ {
    while ((getline line < CHANGES_FILE) > 0) print line
    print ""
    skip = 1
    next
  }
  skip && /^project:/ { skip = 0; print; next }
  skip { next }
  { print }
' CHANGES_FILE="$changes_file" "$msg_file" > "$msg_file.new" && mv "$msg_file.new" "$msg_file"

sh "$repo_root/scripts/check-commit-standards.sh" "$msg_file"

merge_subject=$(head -1 "$msg_file")
merge_body=$(tail -n +2 "$msg_file")

# Merge pinned to the head SHA sampled above: any push after that sample
# makes GitHub refuse the merge instead of landing unreviewed commits.
gh pr merge "$pr" --repo "$target_repo" \
  --squash --delete-branch --match-head-commit "$head_sha" \
  --subject "$merge_subject" --body "$merge_body"

echo "Merged PR #$pr with contract-compliant squash message."
