CXX      ?= c++
CXXFLAGS := -std=c++17 -O2 -Wall -Wextra -pthread

SIM_SRCS    := src/sim_main.cpp src/net_client.cpp src/pen_decoder.cpp
KINDLE_SRCS := src/kindle_main.cpp src/kindle_app.cpp src/kindle_display.cpp src/canvas_gfx.cpp src/wet_ink.cpp src/net_client.cpp src/pen_decoder.cpp src/shape_snap.cpp src/touch_gestures.cpp src/telemetry.cpp
TEST_SRCS   := ../tests/test_pen_decoder.cpp src/pen_decoder.cpp
FEAT_TESTS  := ../tests/test_kindle_features.cpp src/shape_snap.cpp src/touch_gestures.cpp src/pen_decoder.cpp

DOCKER_IMAGE ?= zk-kindlehf
ARM_CXX      := arm-kindlehf-linux-gnueabihf-g++
ARM_STRIP    := arm-kindlehf-linux-gnueabihf-strip

.PHONY: all sim kindle test clean

all: sim

sim: slate-sim

slate-sim: $(SIM_SRCS) src/protocol.h src/net_client.h src/pen_decoder.h
	$(CXX) $(CXXFLAGS) $(SIM_SRCS) -o $@

test: test-pen-decoder test-kindle-features
	./test-pen-decoder
	./test-kindle-features

test-pen-decoder: $(TEST_SRCS) src/pen_decoder.h
	$(CXX) $(CXXFLAGS) -Isrc $(TEST_SRCS) -o $@

test-kindle-features: $(FEAT_TESTS) src/shape_snap.h src/touch_gestures.h src/pen_decoder.h
	$(CXX) $(CXXFLAGS) -Isrc $(FEAT_TESTS) -o $@

kindle:
	docker run --rm -v "$(CURDIR):/src" -w /src $(DOCKER_IMAGE) sh -c '\
		set -e; \
		$(ARM_CXX) -std=c++17 -O2 -Wall -Wextra -pthread \
			-Ideps/fbink \
			-static-libstdc++ -static-libgcc \
			$(KINDLE_SRCS) deps/fbink/libfbink.a -lX11 -lXext -lz -lm -o slate-kindle.unstripped; \
		$(ARM_STRIP) -o slate-kindle slate-kindle.unstripped; \
		rm -f slate-kindle.unstripped'
	@ls -lh slate-kindle

clean:
	rm -f slate-sim slate-kindle slate-kindle.unstripped test-pen-decoder test-kindle-features
