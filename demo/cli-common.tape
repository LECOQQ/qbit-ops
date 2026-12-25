# Shared settings of the CLI recordings (`make demo-record-cli`), which each
# story tape pulls in with `Source`.
#
# One story per tape, read on a phone as much as on a desktop: a narrow
# terminal and a large font. The Makefile puts `qbit-ops` on PATH and
# points it at the demo instance, so a tape types only the commands a
# reader would.
Set Shell "bash"
Set FontSize 22
Set Width 1100
Set Height 700
Set Padding 20
Set Framerate 12
Set TypingSpeed 45ms
Set WaitTimeout 20s
