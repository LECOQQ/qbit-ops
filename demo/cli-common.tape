# Shared settings of the CLI recordings (`make demo-record-cli`), which each
# story tape pulls in with `Source`.
#
# One story per tape, in a landscape terminal of eighty-two columns, wide
# enough for the tables these stories print. Each tape sets the height of its
# longest screen, then sources `demo/guard.tape` under `Hide`, which points
# `qbit-ops` at the demo instance, so what it shows is only the commands a
# reader would type.
Set Shell "bash"
Set FontSize 22
Set Width 1220
Set Height 600
Set Padding 20
Set Framerate 12
Set TypingSpeed 45ms
Set WaitTimeout 20s
