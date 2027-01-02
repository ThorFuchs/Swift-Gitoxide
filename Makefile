.PHONY: fetch test bridge rust-test swift-test consumer check

test: rust-test swift-test consumer

fetch:
	cd Rust && cargo fetch --locked

bridge:
	python3 Scripts/build-bridge.py

rust-test:
	cd Rust && cargo test --locked --offline

swift-test: bridge
	swift test $(SWIFTPM_FLAGS)

consumer: bridge
	swift build $(SWIFTPM_FLAGS) --package-path Examples/Consumer -c release --product GitoxideConsumer
	python3 -B Examples/Consumer/check.py "$$(swift build $(SWIFTPM_FLAGS) --package-path Examples/Consumer -c release --show-bin-path)/GitoxideConsumer"

check: test
	cd Rust && cargo fmt --check && cargo clippy --locked --offline --all-targets -- -D warnings
