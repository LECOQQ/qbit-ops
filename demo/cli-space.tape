# docs/recipes/free-space.md -- preview a deletion with its files, see
# what it frees, then apply it.
Output demo/output/cli-space.mp4

Source demo/cli-common.tape
# The preview names every torrent: a taller window than the others.
Set Height 800

Sleep 500ms
Type `qbit-ops torrents delete --category sonarr --completed \`
Enter
Type `  --with-data --verbose`
Sleep 700ms
Enter
Wait+Screen /Frees/
Sleep 2s
Screenshot demo/output/cli-space.png
Sleep 3s

Hide
Ctrl+L
Show

Type `qbit-ops torrents delete --category sonarr --completed \`
Enter
Type `  --with-data --no-dry-run`
Sleep 700ms
Enter
Wait+Screen /y\/n/
Sleep 2500ms
Type "y"
Sleep 300ms
Enter
Wait+Screen /APPLIED/
Sleep 4s
