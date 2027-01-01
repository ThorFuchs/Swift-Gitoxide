.PHONY: test bridge rust-test swift-test consumer check

test: rust-test swift-test consumer

bridge:
	python3 Scripts/build-bridge.py

rust-test:
	cd Rust && cargo test --locked --offline

swift-test: bridge
	swift test $(SWIFTPM_FLAGS)

consumer: bridge
	swift run $(SWIFTPM_FLAGS) --package-path Examples/Consumer -c release GitoxideConsumer

check: test
	cd Rust && cargo fmt --check && cargo clippy --locked --offline --all-targets -- -D warnings
