ARG BASE_IMAGE_REGISTRY=registry.tooling.stackstate.io/docker/library
ARG BCI_IMAGE_REGISTRY=registry.tooling.stackstate.io/suse/bci

########################################
# Preparation stage: layout and chmods #
########################################

FROM ${BASE_IMAGE_REGISTRY}/ubuntu:26.04@sha256:a8417def3fc37c2d8cf513fe69ef871d415a45a27847779fae461c5047710edd as builder

WORKDIR /output

COPY stackstate-cluster-agent opt/stackstate-agent/bin/stackstate-cluster-agent
COPY ./conf.d etc/stackstate-agent/conf.d
COPY ./stackstate-cluster.yaml etc/stackstate-agent/stackstate-cluster.yaml
# TODO: are templates no longer present?
#COPY ./dist/templates opt/stackstate-agent/bin/dist/templates
COPY entrypoint.sh .

RUN chmod 755 entrypoint.sh \
    && chmod g+r,g+w,g+X -R etc/stackstate-agent/ \
    && chmod +x opt/stackstate-agent/bin/stackstate-cluster-agent \
    && ln -s /opt/stackstate-agent/bin/stackstate-cluster-agent opt/stackstate-agent/bin/agent

####################################
# Actual docker image construction #
####################################

FROM ${BCI_IMAGE_REGISTRY}/bci-base:15.7@sha256:60f78d5b2dc6ce0410ebe028dfce1cc4e2c72524acd9738fdf01284147fab9e7 AS software
# as per comment here: https://github.com/rancher/rancher/blob/main/package/Dockerfile#L12
# No-op command to create an explicit layer - this fixes a weird buildkit/buildx bug on macos arm
RUN :

FROM ${BCI_IMAGE_REGISTRY}/bci-micro:15.7@sha256:6e09e0016f7beab3c2ebdc15bdf91bcd8eeaff0090a2049be9e99c62ce71219a AS final
LABEL maintainer="StackState <info@stackstate.com>"

ARG user="stackstate-agent"
ENV PATH="/opt/stackstate-agent/bin/:$PATH"

COPY --from=builder /output /
COPY --from=software /usr/bin/find /usr/bin/find
COPY --from=software /usr/bin/sed /usr/bin/sed
COPY --from=software /usr/bin/xargs /usr/bin/xargs
COPY --from=software /usr/bin/grep /usr/bin/grep

# Allow running as an unprivileged user:
# - General case is the stackstate-agent user
# - OpenShift uses a random UID in the root group
#
# Containerd does not preserve permissions when mounting a volume on top
# of an empty folder. Creating .placeholder files as a workaround.
#
RUN echo "$user:x:1000:1000::/home/$user:/bin/bash" >> /etc/passwd && \
    echo "$user:x:1000:" >> /etc/group && \
    mkdir -p /var/log/stackstate/ /var/log/stackstate-agent/ /conf.d /opt/stackstate-agent/run/ && \
    touch /var/log/stackstate/.placeholder && \
    touch /var/log/stackstate-agent/.placeholder && \
    touch /tmp/.placeholder && \
    mkdir /home/$user && \
    chown -R $user:$user /home/$user && \
    chown -R stackstate-agent:root /etc/stackstate-agent/ /var/log/stackstate/ /var/log/stackstate-agent/ /conf.d /tmp/ /opt/stackstate-agent/run/ && \
    chmod g+r,g+w,g+X -R /etc/stackstate-agent/ /var/log/stackstate/ /var/log/stackstate-agent/ /conf.d /tmp/ /opt/stackstate-agent/run/

USER 1000:1000
# Incompatible with the custom metrics API on port 443
# Set STS_EXTERNAL_METRICS_PROVIDER_PORT to a higher value to run as non-root
# USER stackstate-agent

# Leave following directories RW to allow use of readonly rootfs
VOLUME ["/etc/stackstate-agent", "/var/log/stackstate", "/tmp"]

ENTRYPOINT ["/entrypoint.sh"]

# No docker healthcheck, use a HTTP check
# on port 5005 and/or 443 on Kubernetes

CMD ["stackstate-cluster-agent", "start"]
