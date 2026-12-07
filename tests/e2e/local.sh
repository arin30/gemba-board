# The stand-in forge of the rehearsal (docs/rehearsal.md). It needs no network.
# The rehearsal image copies this file into the folder forges of the installed board, and sets GEMBA_FORGE=local.
# gemba/agents/agent_host/forges/README.md tells what each function must do and print.
#
# The repository <owner/name> is the bare git repository ~/gemba-forge/<owner/name>.git. A pull request is one file
# in the folder "pulls" of that repository. The name of the file is the number of the pull request. Its lines are:
#   1 the state (OPEN, CLOSED or MERGED)   2 the branch   3 the work branch   4 the title
#   5 the head commit at the merge, for a merged pull request
# Each pull request is mergeable and its checks passed: this forge has no checks.

forge_root=$HOME/gemba-forge

forge_clone_url() { echo "$forge_root/$1.git"; }

forge_use_repository() { forge_bare=$forge_root/$1.git; }

# bare: prints the bare repository that forge_use_repository named, or the one of the worktree.
bare() { echo "${forge_bare:-$(git config remote.origin.url)}"; }

# line <file> <number>: prints that line of the file of a pull request.
line() { sed -n "${2}p" "$1"; }

# pull <branch or number>: prints the file of the newest pull request with that branch or number. Fails when none exists.
pull() {
  local file found=
  for file in "$(bare)"/pulls/*; do
    [[ -f "$file" ]] || continue
    if [[ "${file##*/}" == "$1" || "$(line "$file" 2)" == "$1" ]]; then found=$file; fi
  done
  [[ -n "$found" ]] && echo "$found"
}

# set_state <file> <state>
set_state() { printf '%s\n' "$2" "$(line "$1" 2)" "$(line "$1" 3)" "$(line "$1" 4)" > "$1"; }

forge_pr_status() { local file; file=$(pull "$1") || return; line "$file" 1; }

forge_pr_url() { local file; file=$(pull "$1") || return; echo "file://$file"; }

forge_pr_merged_head() { local file; file=$(pull "$1") || return 0; line "$file" 5; }

forge_prs_of_branch() {
  local file
  for file in "$(bare)"/pulls/*; do
    if [[ -f "$file" && "$(line "$file" 2)" == "$1" ]]; then echo "${file##*/}"; fi
  done
}

# The file keeps the title. The text of the pull request is not kept.
forge_pr_publish() {
  local base=$1 branch=$2 title=$3 file
  if ! file=$(pull "$branch") || [[ "$(line "$file" 1)" != OPEN ]]; then
    mkdir -p "$(bare)/pulls"
    file=$(bare)/pulls/$(( $(ls "$(bare)/pulls" | wc -l) + 1 ))
  fi
  printf '%s\n' OPEN "$branch" "$base" "$title" > "$file"
  echo "file://$file"
}

forge_pr_close() { local file; file=$(pull "$1") || return; set_state "$file" CLOSED; }

forge_pr_reopen() { local file; file=$(pull "$1") || return; set_state "$file" OPEN; }

forge_pr_state() {
  local file
  file=$(pull "$1") || return
  echo "{\"url\": \"file://$file\", \"state\": \"$(line "$file" 1)\", \"mergeable\": \"MERGEABLE\"," \
    "\"isInMergeQueue\": false, \"failed\": [], \"checks\": \"SUCCESS\"}"
}

forge_pr_facts() {
  local file head
  file=$(pull "$1") || return
  head=$(git --git-dir="$(bare)" rev-parse "refs/heads/$(line "$file" 2)") || return
  echo "$(line "$file" 1) $head MERGEABLE SUCCESS $(line "$file" 3)"
}

# The merge is a merge commit in the bare repository, so the commits of the branch are in the work branch.
forge_pr_merge() {
  local base=$2 commit=${3:-} file branch title head tree merge
  file=$(pull "$1") || return
  branch=$(line "$file" 2) title=$(line "$file" 4)
  head=$(git --git-dir="$(bare)" rev-parse "refs/heads/$branch") || return
  [[ -z "$commit" || "$commit" == "$head" ]] || { echo "the head commit is now $head" >&2; return 1; }
  tree=$(git --git-dir="$(bare)" merge-tree --write-tree "refs/heads/$base" "$head") || return
  merge=$(git --git-dir="$(bare)" commit-tree "$tree" -p "refs/heads/$base" -p "$head" -m "Merge $branch: $title") || return
  git --git-dir="$(bare)" update-ref "refs/heads/$base" "$merge" || return
  printf '%s\n' MERGED "$branch" "$base" "$title" "$head" > "$file"
}

forge_open_prs() {
  forge_use_repository "$1"
  python3 -Ic 'import json, pathlib, subprocess, sys
bare, pulls = pathlib.Path(sys.argv[1]), []
for file in sorted(bare.glob("pulls/*")):
    state, branch, _, title = file.read_text().splitlines()[:4]
    if state == "OPEN":
        head = subprocess.run(["git", "--git-dir", str(bare), "rev-parse", "refs/heads/" + branch],
                              capture_output=True, text=True).stdout.strip()
        pulls.append({"number": int(file.name), "title": title, "url": file.as_uri(), "headRefName": branch,
                      "headRefOid": head, "author": {"login": "rehearsal"}})
print(json.dumps(pulls))' "$forge_bare"
}

forge_set_secret() { echo "not supported" >&2; return 6; }
