# Shared settings of the CLI recordings (`make demo-record-cli`), which each
# story tape pulls in with `Source`.
#
# One story per tape, read on a phone as much as on a desktop: about fifty
# columns and a large font, so the text stays legible in a video 390 pixels
# wide. Each tape sets the height of its longest screen, then sources
# `demo/guard.tape` under `Hide`, which points `qbit-ops` at the demo
# instance, so what it shows is only the commands a reader would type.
Set Shell "bash"
Set FontSize 30
Set Width 1080
Set Height 600
Set Padding 20
Set Framerate 12
Set TypingSpeed 45ms
Set WaitTimeout 20s
