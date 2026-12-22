. /s/lib.sh; trap finish EXIT
al a $A; al b $B
mc mb a/cnpg a/volsync b/cnpg b/volsync >/dev/null
mkdir -p $CTL /work/azure; touch $CTL/buckets
say "buckets ok, Silo in charge"
