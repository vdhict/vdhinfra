FROM python:3.12-alpine

ARG KUBECTL_VERSION=v1.35.3
# Keep equal to GITLEAKS_IMAGE in .github/workflows/pr-checks.yaml: 8.21.2 ignored the [[allowlists]] block of
# .gitleaks.toml, so the nightly scan reopened 66 reviewed findings a day (tsk-2026-12-21-106).
ARG GITLEAKS_VERSION=8.30.1
ARG GITLEAKS_SHA256=551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb
ARG SOPS_VERSION=v3.13.1
ARG TARGETARCH=amd64

RUN apk add --no-cache \
      bash \
      ca-certificates \
      curl \
      git \
      graphviz \
      openssh-client \
      openssl \
      jq \
      mosquitto-clients \
      py3-yaml \
      ttf-dejavu \
      tzdata \
 && curl -fsSL "https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/linux/${TARGETARCH}/kubectl" \
      -o /usr/local/bin/kubectl \
 && chmod +x /usr/local/bin/kubectl \
 && curl -fsSL "https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/gitleaks_${GITLEAKS_VERSION}_linux_x64.tar.gz" \
      -o /tmp/gitleaks.tgz \
 && echo "${GITLEAKS_SHA256}  /tmp/gitleaks.tgz" | sha256sum -c - \
 && tar -xzf /tmp/gitleaks.tgz -C /usr/local/bin gitleaks \
 && rm /tmp/gitleaks.tgz \
 && chmod +x /usr/local/bin/gitleaks \
 && curl -fsSL "https://github.com/getsops/sops/releases/download/${SOPS_VERSION}/sops-${SOPS_VERSION}.linux.${TARGETARCH}" \
      -o /usr/local/bin/sops \
 && chmod +x /usr/local/bin/sops \
 && adduser -D -u 1000 health

# No python deps beyond stdlib — keeps the image small and avoids supply-chain risk.
# All scripts use urllib + subprocess.

USER health
WORKDIR /home/health
ENV PYTHONUNBUFFERED=1 \
    TZ=Europe/Amsterdam

ENTRYPOINT ["/bin/sh", "-c"]
CMD ["echo 'cluster-health image — invoked via CronJob commands'"]
