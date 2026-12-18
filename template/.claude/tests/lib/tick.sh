# Sourced by a shell proof for `tick <seconds>`: a wait that starts no child process, so polling a marker
# costs no process per poll. `read -t` times out on fd 9, a pipe whose one writer never writes. The writer
# ends once the proof's shell does, so it never outlives the proof, even one killed mid-run: `tail --pid`
# spawns nothing; where tail lacks --pid, a one-second liveness loop stands in.
# Never a named fifo here: on Cygwin, processes that share one fifo's read end can hang at exit, each spinning
# a core until killed, and every process a proof starts inherits fd 9.
exec 9< <({ tail --pid=$$ -f /dev/null || while kill -0 $$; do sleep 1 || break; done; } 2>/dev/null)
# A process that outlives its proof finds the writer gone, and its read returns end-of-file at once (any status
# but a timeout's, above 128); that tick sleeps instead, so it waits rather than spins.
tick() { read -t "${1:-0.1}" -u 9 2>/dev/null; [ $? -gt 128 ] || sleep "${1:-0.1}"; }
