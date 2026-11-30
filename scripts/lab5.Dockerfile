FROM ghcr.io/userver-framework/ubuntu-22.04-userver-pg-dev@sha256:fef7b3446ff81dfa37b6b2d2542565dc38221231c8c0d7ce9653ec9a522272a5

USER root
WORKDIR /home/user/lab5
RUN chown user:user /home/user/lab5
COPY --chown=user:user . .
USER user

ENV CPM_SOURCE_CACHE=/home/user/lab5/cmake-cache
RUN mkdir -p "$CPM_SOURCE_CACHE/cpm" vendor \
    && curl -fsSL --retry 3 https://github.com/cpm-cmake/CPM.cmake/releases/download/v0.40.2/CPM.cmake -o "$CPM_SOURCE_CACHE/cpm/CPM_0.40.2.cmake" \
    && echo "c8cdc32c03816538ce22781ed72964dc864b2a34a310d3b7104812a5ca2d835d  $CPM_SOURCE_CACHE/cpm/CPM_0.40.2.cmake" | sha256sum -c - \
    && curl -fsSL --retry 3 https://codeload.github.com/Thalhammer/jwt-cpp/tar.gz/refs/tags/v0.7.2 -o /tmp/jwt.tar.gz \
    && echo "6e815d86c168eb521a27937d603747dec0ca3c39ffc12d6fa72e2cf78a5b02d2  /tmp/jwt.tar.gz" | sha256sum -c - \
    && tar -xzf /tmp/jwt.tar.gz -C vendor

# В этой версии SDK преобразование типа EventType называется Parse.
RUN sed -i 's/lab5::events::FromString(/lab5::events::Parse(/' src/application/event_service.cpp \
    && make build-release NPROCS=4 CMAKE_OPTS=-DCPM_jwt-cpp_SOURCE=/home/user/lab5/vendor/jwt-cpp-0.7.2

EXPOSE 8080
CMD ["./build-release/lab5", "--config", "configs/static_config.yaml", "--config_vars", "configs/config_vars.yaml"]
