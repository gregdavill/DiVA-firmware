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
           -Wall -Wextra -std=c11 -Icommon -I$(BUILD)
LDFLAGS := --gc-sections

COMMON   := common/console.c common/lib.c
HDR      := $(BUILD)/regs.h
BOOT_SRC := boot/crt0.S boot/main.c $(COMMON)
APP_SRC  := app/crt0.S $(wildcard app/*.c) $(COMMON)

all: $(BUILD)/boot.bin $(BUILD)/app.bin

$(HDR): ../soc/registers.rdl ../soc/memory_map.py ../sw/header.py ../platform.py \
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
