# DiVA firmware
#
#   make BUILD=build/fw        -> $(BUILD)/boot.bin, $(BUILD)/app.bin (+ .elf, .lst)
#
# Keep the .elf files: their `.logstr` sections hold the log's format strings, which the host's
# console (`python -m diva.sw.console`) needs to read the log.

BUILD   ?= ../../build/fw
PYTHON  ?= python
CC      := clang
LD      := ld.lld
OBJCOPY := llvm-objcopy
OBJDUMP := llvm-objdump

CFLAGS  := --target=riscv32-unknown-elf -march=rv32im_zicsr_zifencei -mabi=ilp32 -mcmodel=medany \
           -Os -g -ffreestanding -fno-builtin -nostdlib -ffunction-sections -fdata-sections \
           -Wall -Wextra -std=c11 -Icommon -I$(BUILD) \
           -Wframe-larger-than=256 -Werror=frame-larger-than=   # (nothing checks the 1792-byte stack)
LDFLAGS := --gc-sections

COMMON   := common/console.c common/lib.c
HDR      := $(BUILD)/regs.h
RDL      := $(wildcard ../rdl/*.rdl ../rdl/blocks/*.rdl)
BOOT_SRC := boot/crt0.S boot/main.c $(COMMON)
APP_SRC  := app/crt0.S $(wildcard app/*.c) $(COMMON)

all: $(BUILD)/boot.bin $(BUILD)/app.bin

# Host tests of firmware logic, built with the host's compiler against a model of the
# registers: `make BUILD=... agc-test`.
HOSTCC ?= cc
agc-test: test/agc_sim.c app/agc.c $(HDR)
	$(HOSTCC) -O2 -Wall -Wextra -std=c11 -include test/sim_regs.h -Icommon -Iapp -I$(BUILD) \
	    test/agc_sim.c app/agc.c -o $(BUILD)/agc_sim
	$(BUILD)/agc_sim

# An EDID file through the parser, and the poller against a simulated display.
EDID_CFLAGS := -O1 -g -Wall -Wextra -std=c11 -fsanitize=undefined \
               -fno-sanitize-recover=all -Iapp -Itest/stub
edid-test: $(BUILD)/edid_test $(BUILD)/display_test
$(BUILD)/edid_test: test/edid_test.c app/edid.c app/edid.h
	$(HOSTCC) $(EDID_CFLAGS) test/edid_test.c app/edid.c -o $@
$(BUILD)/display_test: test/display_test.c app/display.c app/edid.c app/display.h app/edid.h app/i2c.h
	$(HOSTCC) $(EDID_CFLAGS) test/display_test.c app/display.c app/edid.c -o $@

# The settings, changed by the menu and by the host's commands.
MODEL_SRC := test/model_test.c app/model.c app/menu.c app/command.c app/widgets.c
model-test: $(MODEL_SRC) $(HDR) $(wildcard app/*.h)
	$(HOSTCC) -O1 -g -Wall -Wextra -std=c11 -fsanitize=undefined -fno-sanitize-recover=all \
	    -include test/sim_regs.h -Icommon -Iapp -I$(BUILD) $(MODEL_SRC) -o $(BUILD)/model_test
	$(BUILD)/model_test

# The board's UUID record and the boot screen's formatter.
text-test: test/text_test.c app/board_uuid.c app/splash_format.c app/board.h app/splash.h
	$(HOSTCC) $(EDID_CFLAGS) test/text_test.c app/board_uuid.c app/splash_format.c -o $(BUILD)/text_test
	$(BUILD)/text_test

# The I2C master against a device stopped in the middle of a byte.
i2c-test: test/i2c_test.c app/i2c.c app/i2c.h $(HDR)
	$(HOSTCC) -O1 -g -Wall -Wextra -std=c11 -fsanitize=undefined -fno-sanitize-recover=all \
	    -include test/sim_regs.h -Icommon -Iapp -I$(BUILD) test/i2c_test.c app/i2c.c -o $(BUILD)/i2c_test
	$(BUILD)/i2c_test
# The camera's start-up against simulated cameras.
camera-test: test/camera_test.c app/camera.c app/camera.h app/boson.h $(HDR)
	$(HOSTCC) $(EDID_CFLAGS) -I$(BUILD) -Icommon test/camera_test.c app/camera.c -o $(BUILD)/camera_test
	$(BUILD)/camera_test
# The histogram panel's columns.
histogram-test: test/histogram_test.c app/histogram.c app/histogram.h
	@mkdir -p $(BUILD)
	$(HOSTCC) $(EDID_CFLAGS) test/histogram_test.c app/histogram.c -o $(BUILD)/histogram_test
	$(BUILD)/histogram_test

# The widgets' places, and the spot meter.
widgets-test: test/widgets_test.c app/widgets.c app/widgets.h
	@mkdir -p $(BUILD)
	$(HOSTCC) $(EDID_CFLAGS) test/widgets_test.c app/widgets.c -o $(BUILD)/widgets_test
	$(BUILD)/widgets_test

# The settings' EEPROM format, and the older ones.
settings-test: test/settings_test.c app/settings.c app/settings.h app/model.h $(HDR)
	$(HOSTCC) $(EDID_CFLAGS) -include test/sim_regs.h -Icommon -I$(BUILD) \
	    test/settings_test.c app/settings.c -o $(BUILD)/settings_test
	$(BUILD)/settings_test

.PHONY: camera-test agc-test edid-test model-test text-test i2c-test histogram-test settings-test widgets-test

$(HDR): $(RDL) ../soc/memory_map.py ../sw/header.py ../platform.py \
        ../blocks/video/pipeline.py
	@mkdir -p $(BUILD)
	$(PYTHON) -m diva.sw.header > $@

# Objects per image (LOG_IMAGE tags each image's log records): $(BUILD)/<image>/<dir>_<file>.o
obj = $(addprefix $(BUILD)/$(1)/,$(subst /,_,$(addsuffix .o,$(basename $(2)))))

HEADERS  := $(HDR) $(wildcard common/*.h app/*.h)

define compile
$(call obj,$(1),$(2)): $(2) $(HEADERS)
	@mkdir -p $(BUILD)/$(1)
	$(CC) $(CFLAGS) -DLOG_IMAGE=$(3) -c $$< -o $$@
endef
$(foreach s,$(BOOT_SRC),$(eval $(call compile,boot,$(s),0)))
$(foreach s,$(APP_SRC),$(eval $(call compile,app,$(s),1)))

$(BUILD)/boot.elf: $(call obj,boot,$(BOOT_SRC)) boot/link.ld
	$(LD) $(LDFLAGS) -T boot/link.ld -Map $(BUILD)/boot.map -o $@ $(call obj,boot,$(BOOT_SRC))

$(BUILD)/app.elf: $(call obj,app,$(APP_SRC)) app/link.ld
	$(LD) $(LDFLAGS) -T app/link.ld -Map $(BUILD)/app.map -o $@ $(call obj,app,$(APP_SRC))

$(BUILD)/%.bin: $(BUILD)/%.elf
	$(OBJCOPY) -O binary $< $@
	$(OBJDUMP) -d -S $< > $(BUILD)/$*.lst

clean:
	rm -rf $(BUILD)

.PHONY: all clean
