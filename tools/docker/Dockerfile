# ds3-arm: ARM bare-metal toolchain for the Daisy Seed 3.
#
#   docker build -t ds3-arm tools/docker
#
# daisypack builds its stubs and test apps with it, from the repo root (Git
# Bash on Windows):
#
#   MSYS_NO_PATHCONV=1 docker run --rm -v "$(pwd -W)":/w -w /w ds3-arm \
#       make -C src/stubs/daisy-seed all
#
# The same image is used by other Daisy projects, so it carries a little more
# than daisypack needs (cmake, gdb, netcat, patch, clang-format): keep the
# package list as it is unless every user of the image agrees.
FROM debian:trixie-slim

# Debian dropped gdb-arm-none-eabi; gdb-multiarch is the replacement and
# auto-detects the ARM target from the ELF. The symlink gives it the
# conventional arm-none-eabi-gdb name. netcat-openbsd lets a script probe
# whether a debug server is listening; patch is for builds that patch sources.
#
# gdb here only speaks the GDB remote protocol over TCP to an openocd running on
# the HOST -- Docker Desktop on Windows cannot pass the ST-LINK's USB through to
# a container. See debug/openocd.cfg.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        gcc-arm-none-eabi libnewlib-arm-none-eabi libstdc++-arm-none-eabi-newlib \
        binutils-arm-none-eabi make cmake python3 git ca-certificates \
        gdb-multiarch netcat-openbsd patch \
 && rm -rf /var/lib/apt/lists/* \
 && ln -s /usr/bin/gdb-multiarch /usr/bin/arm-none-eabi-gdb

# clang-format pinned to 10, to match libDaisy's upstream CI
# (.github/workflows/style.yml: DoozyX/clang-format-lint-action, version 10).
# Debian ships 19, whose output differs. daisypack does not use it; it is for
# code that follows libDaisy's style. Lint whole files: git-clang-format is
# not usable here, because git for Windows records nested submodule gitdirs as
# absolute Q:/... paths, which git diff-index trips over inside Linux.
# python-is-python3 because the wheel's git-clang-format wants `env python`.
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3-venv python-is-python3 \
 && rm -rf /var/lib/apt/lists/* \
 && python3 -m venv /opt/clang-format-10 \
 && /opt/clang-format-10/bin/pip install --no-cache-dir clang-format==10.0.1 \
 && ln -s /opt/clang-format-10/bin/clang-format     /usr/local/bin/clang-format \
 && ln -s /opt/clang-format-10/bin/git-clang-format /usr/local/bin/git-clang-format

WORKDIR /w
