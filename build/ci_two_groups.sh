#!/bin/sh
# ci_two_groups.sh <command...>: runs the command as the same user, in at least two groups.
# Used only by .github/workflows/ci.yml, around the test run.
#
# Why: tests/unit/test_secret.py and tests/unit/test_init_scripts.py check that a secret's
# GROUP is enforced, and for that the test user must belong to a second group. They fail,
# never skip, without one. A GitHub-hosted runner's user has several groups; the owner's
# self-hosted runner's user has exactly one. Nothing in a test is changed for this: the job
# gives its user the second group the tests demand.
#
# With two or more groups already: `exec` of the command, nothing else. Otherwise: create the
# group bp-ci-second, add this user to it, and start the command through `sudo -u <this user>`,
# which is what makes a new process take the new membership (a running process keeps the groups
# it started with). The command keeps the same uid, the same primary group and the same
# environment; PATH and LD_LIBRARY_PATH are handed over by name because sudo resets the first
# and always drops the second, and setup-python's interpreter needs both. No file is changed
# except /etc/group (and its shadow), inside a runner container that lives for one job.
set -eu

[ "$#" -ge 1 ] || { echo "usage: ci_two_groups.sh <command...>" >&2; exit 2; }

if [ "$(id -G | wc -w)" -ge 2 ]; then
    exec "$@"
fi

user=$(id -un)
group=bp-ci-second
sudo -n true 2>/dev/null || {
    echo "ci_two_groups.sh: $user has one group and no passwordless sudo to add a second" >&2
    exit 1
}
sudo -n groupadd -f "$group"
sudo -n usermod -a -G "$group" "$user"
exec sudo -n -E -u "$user" env "PATH=$PATH" "LD_LIBRARY_PATH=${LD_LIBRARY_PATH:-}" \
    sh -c '[ "$(id -G | wc -w)" -ge 2 ] || { echo "ci_two_groups.sh: still one group" >&2; exit 1; }; exec "$@"' \
    ci_two_groups "$@"
