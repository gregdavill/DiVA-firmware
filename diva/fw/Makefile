# DiVA firmware
#
#   make BUILD=build/fw        -> $(BUILD)/boot.bin, $(BUILD)/app.bin (+ .elf, .lst)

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

COMMON  := common/console.c common/lib.c
HDR     := $(BUILD)/regs.h

all: $(BUILD)/boot.bin $(BUILD)/app.bin

$(HDR): ../soc/registers.rdl ../soc/system.py ../sw/header.py
	@mkdir -p $(BUILD)
	$(PYTHON) -m diva.sw.header > $@

$(BUILD)/boot.elf: boot/crt0.S boot/main.c boot/link.ld $(COMMON) common/*.h $(HDR)
	$(CC) $(CFLAGS) -c boot/crt0.S -o $(BUILD)/boot_crt0.o
	$(CC) $(CFLAGS) -c boot/main.c -o $(BUILD)/boot_main.o
	$(CC) $(CFLAGS) -c common/console.c -o $(BUILD)/boot_console.o
	$(CC) $(CFLAGS) -c common/lib.c -o $(BUILD)/boot_lib.o
	$(LD) $(LDFLAGS) -T boot/link.ld -Map $(BUILD)/boot.map -o $@ \
	    $(BUILD)/boot_crt0.o $(BUILD)/boot_main.o $(BUILD)/boot_console.o $(BUILD)/boot_lib.o

$(BUILD)/app.elf: app/crt0.S app/main.c app/link.ld $(COMMON) common/*.h $(HDR)
	$(CC) $(CFLAGS) -c app/crt0.S -o $(BUILD)/app_crt0.o
	$(CC) $(CFLAGS) -c app/main.c -o $(BUILD)/app_main.o
	$(CC) $(CFLAGS) -c common/console.c -o $(BUILD)/app_console.o
	$(CC) $(CFLAGS) -c common/lib.c -o $(BUILD)/app_lib.o
	$(LD) $(LDFLAGS) -T app/link.ld -Map $(BUILD)/app.map -o $@ \
	    $(BUILD)/app_crt0.o $(BUILD)/app_main.o $(BUILD)/app_console.o $(BUILD)/app_lib.o

$(BUILD)/%.bin: $(BUILD)/%.elf
	$(OBJCOPY) -O binary $< $@
	$(OBJDUMP) -d -S $< > $(BUILD)/$*.lst

clean:
	rm -rf $(BUILD)

.PHONY: all clean
