#!/usr/bin/env -S just --justfile

set unstable := true
set quiet := true
set shell := ['bash', '-euo', 'pipefail', '-c']

[private]
default:
    just -l

[doc('Run command for main cluster')]
main *args:
    export KUBECONFIG="{{ justfile_dir() }}/kubernetes/main/kubeconfig"; \
    export TALOSCONFIG="{{ justfile_dir() }}/kubernetes/main/talosconfig"; \
    just -f kubernetes/main/.justfile {{ args }}

[doc('Run command for test cluster (Docker)')]
test *args:
    export KUBECONFIG="{{ justfile_dir() }}/kubernetes/test/kubeconfig"; \
    export TALOSCONFIG="{{ justfile_dir() }}/kubernetes/test/talosconfig"; \
    just -f kubernetes/test/.justfile {{ args }}

[doc('Lint all YAML files (repo .yamllint.yaml, as CI; SOPS-encrypted files skipped, their ciphertext lines are long by design)')]
lint:
    git ls-files -z 'kubernetes/*.yaml' 'kubernetes/*.yml' | grep -zvE '\.sops\.ya?ml$' | xargs -0 yamllint -c .yamllint.yaml

[doc('Validate Kubernetes manifests (hack/ci/kubeconform.sh, as CI: CRD catalog, Flux placeholders, non-manifests skipped)')]
validate:
    hack/ci/kubeconform.sh .

[doc('Infrastructure operations CLI (changes, incidents, locks, CMDB)')]
ops *args:
    ./ops/ops {{ args }}
