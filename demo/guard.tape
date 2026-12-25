# Sourced by every tape, under `Hide`, before it types anything else.
#
# A variable of the shell wins over the demo env file, so none of the
# user's `QBIT_*` stays. Then the tape goes on only if `qbit-ops` would
# talk to the demo seeder: otherwise the shell is replaced by one that
# runs nothing, and the `Wait` below fails the recording.
Type@1ms `unset $(compgen -v QBIT_); export QBIT_OPS_ENV_FILE=demo/qbit-ops.env; `
Type@1ms `venv=$(poetry env info --path) && export PATH="$venv/bin:$PATH" && `
Type@1ms `python demo/assert_demo_target.py && printf 'seeder-%s\n' confirmed `
Type@1ms `|| exec cat >/dev/null`
Enter
Wait+Screen /seeder-confirmed/
Ctrl+L
# Short on purpose: the cursor blink starts at the last key, and a longer
# pause would hide it on the first recorded frames.
Sleep 100ms
