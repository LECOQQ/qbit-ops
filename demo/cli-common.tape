# Shared settings of the CLI recordings (`make demo-record-cli`), which each
# story tape pulls in with `Source`.
#
# One story per tape, read on a phone as much as on a desktop: about fifty
# columns and a large font, so the text stays legible in a video 390 pixels
# wide. Each tape sets the height of its longest screen. The Makefile puts
# `qbit-ops` on PATH and points it at the demo instance, so a tape types
# only the commands a reader would.
Set Shell "bash"
Set FontSize 30
Set Width 1080
Set Height 600
Set Padding 20
Set Framerate 12
Set TypingSpeed 45ms
Set WaitTimeout 20s
