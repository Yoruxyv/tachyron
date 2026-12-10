Tachyron dashboard container notices

The static dashboard and its notices are under /usr/share/nginx/html/. This
directory records the Nginx, njs and BusyBox license texts and the installed
Alpine package inventory. For further Alpine package metadata, consult
/lib/apk/db/installed and upstream packaging and source records.

Nginx 1.30.9 source: https://github.com/nginx/nginx/tree/release-1.30.9
njs 1.0.2 source: https://github.com/nginx/njs/tree/1.0.2
BusyBox license: https://github.com/mirror/busybox/blob/371fe9f71d445d18be28c82a2a6d82115c8af19d/LICENSE
Alpine package metadata: https://pkgs.alpinelinux.org/packages
Alpine packaging source: https://gitlab.alpinelinux.org/alpine/aports

For candidate distribution, account for every carried runtime component
against the actual per-platform image. Match BusyBox and other applicable
source obligations to both the source version and Alpine package revision.
Record the corresponding source delivery with the release evidence.
