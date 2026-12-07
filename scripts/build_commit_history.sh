#!/usr/bin/env bash
# Build the endterm Git history as 8 atomic, module-scoped commits.
#
# Timestamps are REAL: the script never sets GIT_AUTHOR_DATE or
# GIT_COMMITTER_DATE, so each commit carries the time you run it.
# To spread the history across Dec 5-7, 2026, run one stage per day:
#
#   Dec 5:  scripts/build_commit_history.sh day1   # commits 1-3
#   Dec 6:  scripts/build_commit_history.sh day2   # commits 4-6
#   Dec 7:  scripts/build_commit_history.sh day3   # commits 7-8 + tags
#
# Other modes:
#   all     make every remaining commit now and tag (single sitting)
#   status  show which of the 8 commits already exist
#   steps   print the exact git commands for each commit, to type by hand
#   --dry-run (after the mode) prints what would be staged, commits nothing
#
# Each commit is skipped if a commit with the same subject already exists,
# so re-running a stage is safe. Run from the repository root.
set -euo pipefail

unset GIT_AUTHOR_DATE GIT_COMMITTER_DATE

MODE="${1:-status}"
DRY_RUN=0
[[ "${2:-}" == "--dry-run" ]] && DRY_RUN=1

cd "$(dirname "$0")/.."

SUBJECTS=(
  "Set up Docker Compose and MinIO private buckets"
  "Add catalogue manifest persistence"
  "Implement chunked SHA-256 ingest pipeline"
  "Build background replicator with hash verification"
  "Add verified restore from backup with loss simulation"
  "Expose file API with bracketed audit logs"
  "Add integration and resilience tests"
  "Document endterm runbook, report and slides"
)

# Paths per commit, ordered so every commit only imports modules from earlier
# commits. Missing paths are reported and skipped.
paths_for() {
  case "$1" in
    1) echo ".gitignore .dockerignore .env.example requirements.txt Dockerfile docker-compose.yml app/__init__.py app/config.py app/storage.py scripts/provision_bucket.py" ;;
    2) echo "app/models app/db.py app/schema.sql" ;;
    3) echo "app/pipeline/__init__.py app/pipeline/ingest.py" ;;
    4) echo "app/pipeline/replicator.py app/worker.py" ;;
    5) echo "app/pipeline/recovery.py scripts/simulate_loss.py" ;;
    6) echo "app/server.py app/main.py" ;;
    7) echo "tests" ;;
    8) echo "README.md report slides evidence scripts/build_commit_history.sh" ;;
  esac
}

die() { echo "ERROR: $*" >&2; exit 1; }

ensure_repo() {
  command -v git >/dev/null || die "git is not installed"
  if [[ ! -d .git ]]; then
    if (( DRY_RUN )); then echo "(dry run) would run: git init -b main"; return; fi
    git init -q -b main
    echo "Initialised a new repository on branch main."
  fi
  git config user.name >/dev/null  || die "set git user.name first (git config user.name 'Your Name')"
  git config user.email >/dev/null || die "set git user.email first"
}

has_commit() {
  [[ -d .git ]] && git rev-parse -q --verify HEAD >/dev/null 2>&1 \
    && git log --format=%s | grep -Fx -- "$1" >/dev/null
}

guard_secrets() {
  # Never let .env or the viva guide into history.
  for f in .env VIVA_DEFENSE_GUIDE.md; do
    if git ls-files --cached --error-unmatch "$f" >/dev/null 2>&1; then
      die "$f is staged or tracked. Add it to .gitignore and run: git rm --cached $f"
    fi
  done
  git check-ignore -q .env || die ".env is not ignored by .gitignore"
  if [[ -e VIVA_DEFENSE_GUIDE.md ]]; then
    git check-ignore -q VIVA_DEFENSE_GUIDE.md || die "VIVA_DEFENSE_GUIDE.md is not ignored by .gitignore"
  fi
}

make_commit() {
  local n="$1" subject="${SUBJECTS[$(( $1 - 1 ))]}"
  if has_commit "$subject"; then
    echo "[$n/8] already exists: $subject"
    return
  fi
  local present=()
  for p in $(paths_for "$n"); do
    if [[ -e "$p" ]]; then present+=("$p"); else echo "  warn: $p not found, skipped"; fi
  done
  if (( DRY_RUN )); then
    echo "[$n/8] would commit: $subject"
    printf '        %s\n' "${present[@]:-<nothing>}"
    return
  fi
  (( ${#present[@]} )) || die "commit $n has no files to add"
  git add -- "${present[@]}"
  if (( n == 8 )); then
    # Final commit sweeps up anything left (respecting .gitignore).
    git add -A
  fi
  guard_secrets
  git diff --cached --quiet && die "commit $n would be empty: $subject"
  git commit -q -m "$subject"
  echo "[$n/8] $(git log -1 --format='%h %ad' --date=iso) $subject"
}

tag_release() {
  if (( DRY_RUN )); then echo "would tag HEAD: endterm, endterm-pre-defense"; return; fi
  [[ "$(git log -1 --format=%s)" == "${SUBJECTS[7]}" ]] || die "HEAD is not the final commit (${SUBJECTS[7]})"
  [[ -z "$(git status --porcelain)" ]] || die "working tree not clean, commit or ignore remaining files before tagging"
  for t in endterm endterm-pre-defense; do
    if git rev-parse -q --verify "refs/tags/$t" >/dev/null; then
      [[ "$(git rev-list -n1 "$t")" == "$(git rev-parse HEAD)" ]] \
        || die "tag $t exists but points at $(git rev-list -n1 --abbrev-commit "$t"), not HEAD. Delete it with: git tag -d $t"
      echo "tag $t already on HEAD"
    else
      git tag -a "$t" -m "Endterm pre-defense: single-node backup and recovery"
      echo "tagged $t -> $(git rev-parse --short HEAD)"
    fi
  done
  echo "Both tags on: $(git log -1 --format='%h %s') ->" $(git tag --points-at HEAD)
  echo "Push with: git push origin main && git push origin endterm endterm-pre-defense"
}

print_steps() {
  echo "# Manual equivalent. Run from the repository root; dates are whatever your clock says."
  echo "git init -b main   # only once"
  local i
  for i in $(seq 1 8); do
    echo
    echo "# Commit $i/8"
    echo "git add $(paths_for "$i")$( (( i == 8 )) && echo ' && git add -A')"
    echo "git status --short   # check: no .env, no VIVA_DEFENSE_GUIDE.md"
    echo "git commit -m \"${SUBJECTS[$((i-1))]}\""
  done
  echo
  echo "# Tags, both on the final commit"
  echo "git tag -a endterm -m \"Endterm pre-defense: single-node backup and recovery\""
  echo "git tag -a endterm-pre-defense -m \"Endterm pre-defense: single-node backup and recovery\""
  echo "git tag --points-at HEAD   # must list both"
  echo "git push origin main && git push origin endterm endterm-pre-defense"
}

run_range() { local i; for (( i=$1; i<=$2; i++ )); do make_commit "$i"; done; }

case "$MODE" in
  status)
    for i in $(seq 1 8); do
      if has_commit "${SUBJECTS[$((i-1))]}"; then s="done"; else s="todo"; fi
      printf '[%d/8] %-4s %s\n' "$i" "$s" "${SUBJECTS[$((i-1))]}"
    done ;;
  day1) ensure_repo; run_range 1 3 ;;
  day2) ensure_repo; has_commit "${SUBJECTS[2]}" || die "run day1 first"; run_range 4 6 ;;
  day3) ensure_repo; has_commit "${SUBJECTS[5]}" || die "run day2 first"; run_range 7 8; tag_release ;;
  all)  ensure_repo; run_range 1 8; tag_release ;;
  steps) print_steps ;;
  *) die "usage: $0 {status|steps|day1|day2|day3|all} [--dry-run]" ;;
esac
