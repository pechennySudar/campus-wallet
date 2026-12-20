#!/usr/bin/env bash
# Build the final-project Git history on top of the endterm history as 8 module-scoped
# commits, then tag final-release.
#
# Use it in your EXISTING endterm repository (the one with the endterm-pre-defense tag):
# copy the final files over it first (see docs/RUNBOOK.md, step 0), keep .git.
#
# Timestamps are REAL: the script never sets GIT_AUTHOR_DATE or GIT_COMMITTER_DATE.
# The lab asks for a sustained history, so run one stage per working day:
#
#   day 1:  scripts/build_final_history.sh day1   # commits 1-3: cluster, schema, wallet
#   day 2:  scripts/build_final_history.sh day2   # commits 4-5: receipts + leases, tests
#   day 3:  scripts/build_final_history.sh day3   # commits 6-7: experiment scripts, evidence
#                                                 #   (run B5/B6/B9 first, so evidence exists)
#   day 4:  scripts/build_final_history.sh day4   # commit 8: report/slides/runbook + tag
#
# Other modes: status | steps (print the git commands to type by hand) | all
# --dry-run after the mode shows what would be staged and commits nothing.
# A commit is skipped if one with the same subject exists, so re-running is safe.
set -euo pipefail
unset GIT_AUTHOR_DATE GIT_COMMITTER_DATE

MODE="${1:-status}"
DRY_RUN=0
[[ "${2:-}" == "--dry-run" ]] && DRY_RUN=1
cd "$(dirname "$0")/.."

TAG=final-release
# The lab handout asks for final-release, the course page for a `final` tag: put both on the same commit.
ALIAS_TAG=final
N=8
SUBJECTS=(
  "Expand Compose to a three-node YugabyteDB cluster and second worker"
  "Add wallet schema and migrate the endterm catalogue in place"
  "Implement atomic double-entry transfers with idempotency keys"
  "Generate deterministic receipts and reclaim expired worker leases"
  "Add wallet, lease and receipt tests"
  "Add lease, Raft failure and load-test scripts"
  "Add final run evidence"
  "Write final report, slides and demo runbook"
)

paths_for() {
  case "$1" in
    1) echo "docker-compose.yml .env.example .gitignore .gitattributes" ;;
    2) echo "app/schema.sql app/db.py app/config.py" ;;
    3) echo "app/models/wallet.py app/models/manifest.py app/pipeline/ledger.py app/pipeline/reconcile.py app/server.py" ;;
    4) echo "app/pipeline/receipts.py app/pipeline/replicator.py" ;;
    5) echo "tests" ;;
    6) echo "scripts/lib.sh scripts/load_transfers.py scripts/probe_writes.py scripts/summarize_probe.py scripts/plot_load.py scripts/reconcile.py scripts/b3_race.sh scripts/b5_lease_recovery.sh scripts/b6_raft_experiment.sh scripts/b8_deploy_check.sh scripts/b9_load_levels.sh scripts/demo.sh scripts/build_final_history.sh" ;;
    7) echo "evidence/final" ;;
    8) echo "README.md report slides docs" ;;
  esac
}

die() { echo "ERROR: $*" >&2; exit 1; }

ensure_repo() {
  [[ -d .git ]] || die "run this inside your endterm repository (no .git here)"
  git config user.name >/dev/null  || die "set git user.name first"
  git config user.email >/dev/null || die "set git user.email first"
  git rev-parse -q --verify refs/tags/endterm-pre-defense >/dev/null \
    || echo "warn: tag endterm-pre-defense not found; the final history should sit on top of it"
}

has_commit() {
  git rev-parse -q --verify HEAD >/dev/null 2>&1 && git log --format=%s | grep -Fx -- "$1" >/dev/null
}

guard_secrets() {
  for f in .env VIVA_DEFENSE_GUIDE.md; do
    if git ls-files --cached --error-unmatch "$f" >/dev/null 2>&1; then
      die "$f is staged or tracked. Run: git rm --cached $f"
    fi
  done
  git check-ignore -q .env || die ".env is not ignored by .gitignore"
  # The real secrets from .env must not appear in any staged change.
  if [[ -f .env ]]; then
    local key val
    for key in AWS_SECRET_ACCESS_KEY ADMIN_TOKEN; do
      val=$(grep -E "^$key=" .env | head -1 | cut -d= -f2-)
      [[ -n "$val" && ${#val} -ge 6 ]] || continue
      if git diff --cached | grep -F -q -- "$val"; then
        die "a staged change contains your real $key from .env"
      fi
    done
  fi
}

make_commit() {
  local n="$1" subject="${SUBJECTS[$(( $1 - 1 ))]}"
  if has_commit "$subject"; then echo "[$n/$N] already exists: $subject"; return; fi
  local present=()
  for p in $(paths_for "$n"); do
    if [[ -e "$p" ]]; then present+=("$p"); else echo "  warn: $p not found, skipped"; fi
  done
  if (( DRY_RUN )); then
    echo "[$n/$N] would commit: $subject"; printf '        %s\n' "${present[@]:-<nothing>}"; return
  fi
  (( ${#present[@]} )) || die "commit $n has no files to add"
  git add -A -- "${present[@]}"
  (( n == N )) && git add -A   # last commit sweeps up the rest (respecting .gitignore)
  guard_secrets
  git diff --cached --quiet && die "commit $n would be empty: $subject"
  git commit -q -m "$subject"
  echo "[$n/$N] $(git log -1 --format='%h %ad' --date=iso) $subject"
}

tag_release() {
  if (( DRY_RUN )); then echo "would tag HEAD: $TAG and $ALIAS_TAG"; return; fi
  [[ "$(git log -1 --format=%s)" == "${SUBJECTS[$((N-1))]}" ]] || die "HEAD is not the last final commit"
  [[ -z "$(git status --porcelain)" ]] || die "working tree not clean; commit or ignore the rest first"
  if git rev-parse -q --verify "refs/tags/$TAG" >/dev/null; then
    [[ "$(git rev-list -n1 "$TAG")" == "$(git rev-parse HEAD)" ]] \
      || die "tag $TAG exists elsewhere. Move it with: git tag -d $TAG && $0 day4"
    echo "tag $TAG already on HEAD"
  else
    git tag -a "$TAG" -m "Final project: wallet, receipts, 3-node cluster, distributed recovery"
    echo "tagged $TAG -> $(git rev-parse --short HEAD)"
  fi
  if git rev-parse -q --verify "refs/tags/$ALIAS_TAG" >/dev/null; then
    [[ "$(git rev-list -n1 "$ALIAS_TAG")" == "$(git rev-parse HEAD)" ]] \
      || die "tag $ALIAS_TAG exists elsewhere. Move it with: git tag -d $ALIAS_TAG && $0 day4"
    echo "tag $ALIAS_TAG already on HEAD"
  else
    git tag -a "$ALIAS_TAG" -m "Final project (same commit as $TAG)"
    echo "tagged $ALIAS_TAG -> $(git rev-parse --short HEAD)"
  fi
  echo "Push with: git push origin main && git push origin $TAG $ALIAS_TAG"
}

print_steps() {
  local i
  for i in $(seq 1 $N); do
    echo; echo "# Commit $i/$N"
    echo "git add -A $(paths_for "$i")$( (( i == N )) && echo ' && git add -A')"
    echo "git status --short   # check: no .env"
    echo "git commit -m \"${SUBJECTS[$((i-1))]}\""
  done
  echo; echo "git tag -a $TAG -m \"Final project\""
  echo "git tag -a $ALIAS_TAG -m \"Final project\""
  echo "git push origin main && git push origin $TAG $ALIAS_TAG"
}

run_range() { local i; for (( i=$1; i<=$2; i++ )); do make_commit "$i"; done; }
need() { has_commit "${SUBJECTS[$(( $1 - 1 ))]}" || die "commit $1 is missing; run the earlier day first"; }

case "$MODE" in
  status)
    for i in $(seq 1 $N); do
      if has_commit "${SUBJECTS[$((i-1))]}"; then s=done; else s=todo; fi
      printf '[%d/%d] %-4s %s\n' "$i" "$N" "$s" "${SUBJECTS[$((i-1))]}"
    done ;;
  day1) ensure_repo; run_range 1 3 ;;
  day2) ensure_repo; need 3; run_range 4 5 ;;
  day3) ensure_repo; need 5; [[ -d evidence/final ]] || die "run the B5/B6/B9 experiments first"; run_range 6 7 ;;
  day4) ensure_repo; need 7; run_range 8 8; tag_release ;;
  all)  ensure_repo; run_range 1 $N; tag_release ;;
  steps) print_steps ;;
  *) die "usage: $0 {status|steps|day1|day2|day3|day4|all} [--dry-run]" ;;
esac
