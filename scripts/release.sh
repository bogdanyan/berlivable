#!/bin/sh
# Publishes what is on GitHub's `main`: a tag, a GitHub release, and the branch `production`, which
# Vercel deploys. Run it with `make release VERSION=1.2.3`. Local changes play no part.
set -eu

stop() {
  echo "$1" >&2
  exit 1
}

version=${1:-}
echo "$version" | grep -Eq '^[0-9]+(\.[0-9]+)+(-[A-Za-z0-9.]+)?$' ||
  stop 'Name the version, for example: make release VERSION=0.9.0'
tag="v$version"

git fetch --quiet --tags origin '+refs/heads/*:refs/remotes/origin/*'
commit=$(git rev-parse origin/main)
if git rev-parse --quiet --verify "refs/tags/$tag" >/dev/null; then
  stop "$tag exists already."
fi

live=$(git rev-parse --quiet --verify refs/remotes/origin/production || true)
if [ -n "$live" ]; then
  [ "$live" != "$commit" ] || stop 'This commit is online already.'
  git merge-base --is-ancestor "$live" "$commit" ||
    stop 'The branch production holds commits that are not in main.'
fi

# A commit that touches neither app has no runs.
runs=$(gh run list --commit "$commit" --json name,status,conclusion \
  --jq '.[] | "\(.name): \(if .status == "completed" then .conclusion else .status end)"')
if echo "$runs" | grep -Ev '^$|: success$' >&2; then
  stop 'The checks of main have not all passed.'
fi

echo "Release $tag of $(git log -1 --format='%h %s' "$commit")"
echo "Checks: ${runs:-none ran for this commit}"
if [ -n "$live" ]; then
  echo
  git log --no-merges --format='  %s' "$live..$commit"
  if ! git diff --quiet "$live" "$commit" -- backend/alembic/versions; then
    echo
    echo 'The database changes. Run `make prod-migrate` first.'
  fi
fi
printf '\nThis changes the public site. Type "release" to continue: '
read -r answer || answer=
[ "$answer" = release ] || stop 'Stopped. Nothing was released.'

git push --quiet --atomic origin "$commit:refs/tags/$tag" "$commit:refs/heads/production"
gh release create "$tag" --verify-tag --title "Berlivable $version" --generate-notes ||
  stop "The code is released, but the page on GitHub is missing. Create it for $tag by hand."
