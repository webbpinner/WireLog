#!/bin/bash
#
# Run one of WireLog's management commands, the same way for either install:
#
#   ./manage.sh createsuperuser
#   ./manage.sh changepassword <username>
#   ./manage.sh write_cruise_package
#
# Docker (WIRELOG_INSTALL=docker in .env, the default): in the web container.
# Stand-alone: with WireLog's Python environment, as the user that owns persistent/
# (wirelog), through sudo when you're someone else.
#
# And the winch simulator (simulate_winch), in the background:
#
#   ./manage.sh simulate start [options]   # default: --demo-setup --auto-casts
#   ./manage.sh simulate status
#   ./manage.sh simulate logs
#   ./manage.sh simulate stop
#   ./manage.sh simulate clean             # stop, then delete what it made
#
# Docker: the simulator service's own container, wirelog-simulator. Stand-alone: a transient
# systemd unit, wirelog-simulator (sudo).

set -e

cd "$(dirname "$0")"

if [ -r .env ]; then
    INSTALL=$(sed -n 's/^WIRELOG_INSTALL=//p' .env | tail -n 1 | tr -d "\"' ")
elif [ -x .venv/bin/python ]; then
    INSTALL=standalone  # .env is wirelog's alone (mode 600): only a stand-alone install has .venv
fi
[ "${INSTALL:-docker}" = "standalone" ] && INSTALL=standalone || INSTALL=docker
SIMULATOR=wirelog-simulator

manage() {
    if [ "$INSTALL" = "standalone" ]; then
        OWNER=$(stat -c %U persistent)
        if [ "$(id -un)" = "$OWNER" ]; then
            .venv/bin/python manage.py "$@"
        else
            sudo -u "$OWNER" .venv/bin/python manage.py "$@"
        fi
    elif [ -t 0 ] && [ -t 1 ]; then
        docker compose exec web python manage.py "$@"
    else  # No terminal (cron, a pipe): docker compose exec needs -T
        docker compose exec -T web python manage.py "$@"
    fi
}

simulator_running() {
    if [ "$INSTALL" = "standalone" ]; then
        systemctl is-active --quiet "$SIMULATOR"
    else
        [ "$(docker inspect --format '{{.State.Running}}' "$SIMULATOR" 2>/dev/null)" = "true" ]
    fi
}

simulator_log() {  # what this run said last; -f to follow
    if [ "$INSTALL" = "standalone" ]; then
        # This run only: by its invocation while it runs, else since it was started ($SINCE)
        INVOCATION=$(systemctl show --property InvocationID --value "$SIMULATOR" 2>/dev/null)
        if [ -n "$INVOCATION" ]; then
            set -- "$1" "$2" "_SYSTEMD_INVOCATION_ID=$INVOCATION"
        else
            set -- "$1" "$2" --unit "$SIMULATOR" --since "$SINCE"
        fi
        sudo journalctl --no-pager --lines "${2:-20}" $1 "${@:3}"
    else
        docker logs --tail "${2:-20}" $1 "$SIMULATOR"
    fi
}

simulator_stop() {
    if [ "$INSTALL" = "standalone" ]; then
        sudo systemctl stop "$SIMULATOR" 2>/dev/null || true
    else
        docker stop "$SIMULATOR" >/dev/null 2>&1 || true
        docker rm "$SIMULATOR" >/dev/null 2>&1 || true
    fi
}

simulate() {
    case "$1" in
    start)
        shift
        if simulator_running; then
            echo "The simulator is running already: ./manage.sh simulate stop first."
            exit 1
        fi
        [ $# -eq 0 ] && set -- --demo-setup --auto-casts
        if [ "$INSTALL" = "standalone" ]; then
            OWNER=$(stat -c %U persistent)
            SINCE=$(date '+%Y-%m-%d %H:%M:%S')
            sudo systemd-run --quiet --collect --unit "$SIMULATOR" \
                --uid "$OWNER" --gid "$(id -gn "$OWNER")" --working-directory "$PWD" \
                "$PWD/.venv/bin/python" -u manage.py simulate_winch "$@"
        else
            docker rm "$SIMULATOR" >/dev/null 2>&1 || true  # one stopped earlier
            docker compose --progress quiet run --detach --no-deps --name "$SIMULATOR" simulator \
                python -u manage.py simulate_winch "$@" >/dev/null
        fi
        sleep 5
        if simulator_running; then
            simulator_log "" 10
            echo
            echo "The simulator is running: ./manage.sh simulate logs to follow it, ./manage.sh simulate stop to stop it."
        else
            echo "The simulator stopped:"
            simulator_log "" 20
            simulator_stop
            exit 1
        fi
        ;;
    stop)
        if simulator_running; then
            simulator_stop
            echo "Stopped the simulator. ./manage.sh simulate clean deletes what it made."
        else
            simulator_stop
            echo "The simulator isn't running."
        fi
        ;;
    status)
        if simulator_running; then
            echo "The simulator is running. What it said last:"
            simulator_log "" 10
        else
            echo "The simulator isn't running."
        fi
        ;;
    logs)
        simulator_running || { echo "The simulator isn't running."; exit 1; }
        simulator_log -f 20
        ;;
    clean)
        if simulator_running; then
            simulator_stop
            echo "Stopped the simulator."
        fi
        manage simulate_winch --clean
        ;;
    *)
        echo "Usage: ./manage.sh simulate start [simulate_winch options] | status | logs | stop | clean"
        exit 1
        ;;
    esac
}

if [ "$1" = "simulate" ]; then
    shift
    simulate "$@"
else
    manage "$@"
fi
