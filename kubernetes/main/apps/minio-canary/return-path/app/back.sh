. /s/lib.sh; al
copy_live b a back
for k in enc/e1 enc/enew1; do case "$(mc --json stat a/$k)" in *AES256*) say "sse on A $k ok";; *) say "sse on A $k MISSING"; exit 1;; esac; done
