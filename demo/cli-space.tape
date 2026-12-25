# docs/recipes/free-space.md -- preview a deletion with its files, see
# what it frees, then apply it.
Output demo/output/cli-space.mp4

Source demo/cli-common.tape
# The listing stands above the confirmation: the tallest of the four.
Set Height 600

Hide
Source demo/guard.tape
Show

Sleep 500ms
Type `qbit-ops torrents delete \`
Enter
Type `  --category sonarr --completed \`
Enter
Type `  --with-data`
Sleep 700ms
Enter
Wait+Screen /Frees/
Sleep 2s
Screenshot demo/output/cli-space.png
Sleep 3s

Hide
Ctrl+L
Show

Type `qbit-ops torrents delete \`
Enter
Type `  --category sonarr --completed \`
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
