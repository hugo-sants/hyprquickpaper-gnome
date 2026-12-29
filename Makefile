CARGO ?= cargo
CARGO_TARGET_DIR ?= target
RELEASE := $(abspath $(CARGO_TARGET_DIR))/release
CONFIG := $(if $(wildcard config.json),$(CURDIR)/config.json,)

.PHONY: build run test check install install-extension uninstall uninstall-extension cache

build:
	$(CARGO) build --workspace --release --locked --target-dir "$(CARGO_TARGET_DIR)"

run: build
	$(if $(CONFIG),HYPRQUICKPAPER_CONFIG="$(CONFIG)") "$(RELEASE)/hyprquickpaper"

cache: build
	$(if $(CONFIG),HYPRQUICKPAPER_CONFIG="$(CONFIG)") "$(RELEASE)/hyprquickpaper" --cache

test:
	$(CARGO) test --workspace --locked --target-dir "$(CARGO_TARGET_DIR)"

check:
	$(CARGO) fmt --all --check
	$(CARGO) clippy --workspace --locked --all-targets --target-dir "$(CARGO_TARGET_DIR)" -- -D warnings

install:
	@$(CARGO) build --workspace --release --locked --quiet --target-dir "$(CARGO_TARGET_DIR)"
	@bash scripts/install.sh "$(RELEASE)"
	@bash scripts/extension.sh install

install-extension:
	@bash scripts/extension.sh install

uninstall-extension:
	@bash scripts/extension.sh uninstall

uninstall:
	@bash scripts/uninstall.sh
