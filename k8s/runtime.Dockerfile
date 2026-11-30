FROM mai-devsecops-lab5:761a40c AS pack
USER root
RUN set -eu; \
    root=/tmp/runtime; \
    mkdir -p "$root/home/user/lab5/build-release" "$root/etc" "$root/tmp"; \
    chmod 1777 "$root/tmp"; \
    cp build-release/lab5 "$root/home/user/lab5/build-release/"; \
    cp -a configs "$root/home/user/lab5/"; \
    ldd build-release/lab5 | awk '/=> \// {print $3} $1 ~ /^\// {print $1}' | \
    xargs -r -I '{}' cp -L --parents '{}' "$root"; \
    cp -L --parents /lib/x86_64-linux-gnu/libnss_dns.so.2 /lib/x86_64-linux-gnu/libnss_files.so.2 \
    /etc/nsswitch.conf /etc/passwd /etc/group /etc/ld.so.cache /etc/ssl/certs/ca-certificates.crt "$root"; \
    cp -a --parents /usr/share/zoneinfo "$root"

FROM scratch
COPY --from=pack /tmp/runtime/ /
WORKDIR /home/user/lab5
USER 1000:1000
EXPOSE 8080
CMD ["./build-release/lab5", "--config", "configs/static_config.yaml", "--config_vars", "configs/config_vars.yaml"]
