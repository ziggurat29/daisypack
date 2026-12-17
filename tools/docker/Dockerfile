# ds3-arm: ARM bare-metal toolchain for the Daisy Seed 3.
# Deliberately separate from other images.
#
#   docker build -t ds3-arm tools/docker
#   docker run --rm -v "$PWD":/w -w /w ds3-arm make ...
FROM debian:trixie-slim

# Debian dropped gdb-arm-none-eabi; gdb-multiarch is the replacement and
# auto-detects the ARM target from the ELF. The symlink is so that libDaisy's
# core/Makefile, which invokes $(PREFIX)gdb, finds it under the expected name.
# netcat-openbsd is for that same Makefile's `nc -z` reachability probe.
# patch is for this project's Makefile, which overlays test hooks on a staged
# copy of the bootloader sources (PATCHES=...).
#
# gdb here only speaks the GDB remote protocol over TCP to an openocd running on
# the HOST -- Docker Desktop on Windows cannot pass the ST-LINK's USB through to
# a container. See debug.sh and debug/openocd.cfg.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        gcc-arm-none-eabi libnewlib-arm-none-eabi libstdc++-arm-none-eabi-newlib \
        binutils-arm-none-eabi make cmake python3 git ca-certificates \
        gdb-multiarch netcat-openbsd patch \
 && rm -rf /var/lib/apt/lists/* \
 && ln -s /usr/bin/gdb-multiarch /usr/bin/arm-none-eabi-gdb

# clang-format pinned to 10, to match libDaisy's upstream CI
# (.github/workflows/style.yml: DoozyX/clang-format-lint-action, version 10).
# Debian ships 19, whose output differs. Run it as `./build.sh format-check`.
# git-clang-format is not usable here: git for Windows records libDaisy's
# nested submodule gitdirs as absolute Q:/... paths, which git diff-index
# trips over inside Linux. Whole-file linting is what upstream CI does anyway.
# python-is-python3 because the wheel's git-clang-format wants `env python`.
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3-venv python-is-python3 \
 && rm -rf /var/lib/apt/lists/* \
 && python3 -m venv /opt/clang-format-10 \
 && /opt/clang-format-10/bin/pip install --no-cache-dir clang-format==10.0.1 \
 && ln -s /opt/clang-format-10/bin/clang-format     /usr/local/bin/clang-format \
 && ln -s /opt/clang-format-10/bin/git-clang-format /usr/local/bin/git-clang-format

WORKDIR /w
