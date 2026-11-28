// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * HP WMI hotkeys
 *
 * Copyright (C) 2008 Red Hat <mjg@redhat.com>
 * Copyright (C) 2010, 2011 Anssi Hannula <anssi.hannula@iki.fi>
 *
 * Portions based on wistron_btns.c:
 * Copyright (C) 2005 Miloslav Trmac <mitr@volny.cz>
 * Copyright (C) 2005 Bernhard Rosenkraenzer <bero@arklinux.org>
 * Copyright (C) 2005 Dmitry Torokhov <dtor@mail.ru>
 */

#define pr_fmt(fmt) KBUILD_MODNAME ": " fmt

#include <linux/acpi.h>
#include <linux/array_size.h>
#include <linux/bitfield.h>
#include <linux/bits.h>
#include <linux/cleanup.h>
#include <linux/compiler_attributes.h>
#include <linux/dmi.h>
#include <linux/fixp-arith.h>
#include <linux/hwmon.h>
#include <linux/init.h>
#include <linux/input.h>
#include <linux/input/sparse-keymap.h>
#include <linux/kernel.h>
#include <linux/kstrtox.h>
#include <linux/led-class-multicolor.h>
#include <linux/leds.h>
#include <linux/limits.h>
#include <linux/minmax.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/platform_device.h>
#include <linux/platform_profile.h>
#include <linux/power_supply.h>
#include <linux/rfkill.h>
#include <linux/slab.h>
#include <linux/string.h>
#include <linux/types.h>
#include <linux/version.h>
#include <linux/workqueue.h>

#include <acpi/battery.h>

#ifndef ACPI_AC_CLASS
#define ACPI_AC_CLASS "ac_adapter"
#endif

MODULE_AUTHOR("Matthew Garrett <mjg59@srcf.ucam.org>");
MODULE_DESCRIPTION("HP laptop WMI driver");
MODULE_LICENSE("GPL");

MODULE_ALIAS("wmi:95F24279-4D7B-4334-9387-ACCDC67EF61C");
MODULE_ALIAS("wmi:5FB7F034-2C63-45E9-BE91-3D44E2C707E4");

#define HPWMI_EVENT_GUID "95F24279-4D7B-4334-9387-ACCDC67EF61C"
#define HPWMI_BIOS_GUID "5FB7F034-2C63-45E9-BE91-3D44E2C707E4"

enum hp_ec_offsets {
	HP_EC_OFFSET_UNKNOWN				= 0x00,
	HP_NO_THERMAL_PROFILE_OFFSET			= 0x01,
	HP_VICTUS_S_EC_THERMAL_PROFILE_OFFSET		= 0x59,
	HP_OMEN_EC_THERMAL_PROFILE_FLAGS_OFFSET		= 0x62,
	HP_OMEN_EC_THERMAL_PROFILE_TIMER_OFFSET		= 0x63,
	HP_OMEN_EC_THERMAL_PROFILE_OFFSET		= 0x95,
};

#define HP_FAN_SPEED_AUTOMATIC	 0x00
#define HP_POWER_LIMIT_DEFAULT	 0x00
#define HP_COLOR_TABLE_PADDING	 25
#define HP_POWER_LIMIT_NO_CHANGE 0xFF
#define HPWMI_MUX_MODE_UMA		BIT(0)
#define HPWMI_MUX_MODE_HYBRID		BIT(1)
#define HPWMI_MUX_MODE_DISCRETE		BIT(2)
#define HPWMI_MUX_MODE_OPTIMUS		BIT(3)
#define HPWMI_MUX_MODE_MASK		GENMASK(6, 0)
#define HPWMI_MUX_LEGACY_MASK		(HPWMI_MUX_MODE_HYBRID | HPWMI_MUX_MODE_DISCRETE)

#define zero_if_sup(tmp) (zero_insize_support?0:sizeof(tmp)) // use when zero insize is required

enum hp_thermal_profile_omen_v0 {
	HP_OMEN_V0_THERMAL_PROFILE_DEFAULT		= 0x00,
	HP_OMEN_V0_THERMAL_PROFILE_PERFORMANCE		= 0x01,
	HP_OMEN_V0_THERMAL_PROFILE_COOL			= 0x02,
};

enum hp_thermal_profile_omen_v1 {
	HP_OMEN_V1_THERMAL_PROFILE_DEFAULT		= 0x30,
	HP_OMEN_V1_THERMAL_PROFILE_PERFORMANCE		= 0x31,
	HP_OMEN_V1_THERMAL_PROFILE_COOL			= 0x50,
};

enum hp_thermal_profile_omen_flags {
	HP_OMEN_EC_FLAGS_TURBO				= 0x04,
	HP_OMEN_EC_FLAGS_NOTIMER			= 0x02,
	HP_OMEN_EC_FLAGS_JUSTSET			= 0x01,
};

enum hp_thermal_profile_victus {
	HP_VICTUS_THERMAL_PROFILE_DEFAULT		= 0x00,
	HP_VICTUS_THERMAL_PROFILE_PERFORMANCE		= 0x01,
	HP_VICTUS_THERMAL_PROFILE_QUIET			= 0x03,
};

enum hp_thermal_profile_victus_s {
	HP_VICTUS_S_THERMAL_PROFILE_DEFAULT		= 0x00,
	HP_VICTUS_S_THERMAL_PROFILE_PERFORMANCE		= 0x01,
};

enum hp_thermal_profile {
	HP_THERMAL_PROFILE_PERFORMANCE			= 0x00,
	HP_THERMAL_PROFILE_DEFAULT			= 0x01,
	HP_THERMAL_PROFILE_COOL				= 0x02,
	HP_THERMAL_PROFILE_QUIET			= 0x03,
};


struct thermal_profile_params {
	u8 performance;
	u8 balanced;
	u8 low_power;
	u8 ec_tp_offset;
};

static const struct thermal_profile_params victus_s_thermal_params = {
	.performance	= HP_VICTUS_S_THERMAL_PROFILE_PERFORMANCE,
	.balanced	= HP_VICTUS_S_THERMAL_PROFILE_DEFAULT,
	.low_power	= HP_VICTUS_S_THERMAL_PROFILE_DEFAULT,
	.ec_tp_offset	= HP_EC_OFFSET_UNKNOWN,
};

static const struct thermal_profile_params omen_v1_thermal_params = {
	.performance	= HP_OMEN_V1_THERMAL_PROFILE_PERFORMANCE,
	.balanced	= HP_OMEN_V1_THERMAL_PROFILE_DEFAULT,
	.low_power	= HP_OMEN_V1_THERMAL_PROFILE_DEFAULT,
	.ec_tp_offset	= HP_VICTUS_S_EC_THERMAL_PROFILE_OFFSET,
};

static const struct thermal_profile_params omen_v1_legacy_thermal_params = {
	.performance	= HP_OMEN_V1_THERMAL_PROFILE_PERFORMANCE,
	.balanced	= HP_OMEN_V1_THERMAL_PROFILE_DEFAULT,
	.low_power	= HP_OMEN_V1_THERMAL_PROFILE_DEFAULT,
	.ec_tp_offset	= HP_OMEN_EC_THERMAL_PROFILE_OFFSET,
};

static const struct thermal_profile_params omen_v1_no_ec_thermal_params = {
	.performance	= HP_OMEN_V1_THERMAL_PROFILE_PERFORMANCE,
	.balanced	= HP_OMEN_V1_THERMAL_PROFILE_DEFAULT,
	.low_power	= HP_OMEN_V1_THERMAL_PROFILE_DEFAULT,
	.ec_tp_offset	= HP_NO_THERMAL_PROFILE_OFFSET,
};

struct hp_wmi_fan_profile_params {
	int (*get_fan_speed)(int fan);
	bool fan_table;
};

struct hp_wmi_board_params {
	const struct thermal_profile_params *thermal_profile;
	const struct hp_wmi_fan_profile_params *fan_profile;
};

static int hp_wmi_get_fan_speed_victus_s(int fan);

static const struct hp_wmi_fan_profile_params victus_s_fan_profile_params = {
	.get_fan_speed	= hp_wmi_get_fan_speed_victus_s,
	.fan_table	= true,
};

static const struct hp_wmi_board_params victus_s_board_params = {
	.thermal_profile	= &victus_s_thermal_params,
	.fan_profile		= &victus_s_fan_profile_params,
};

static const struct hp_wmi_board_params omen_v1_board_params = {
	.thermal_profile	= &omen_v1_thermal_params,
	.fan_profile		= &victus_s_fan_profile_params,
};

static const struct hp_wmi_board_params omen_v1_legacy_board_params = {
	.thermal_profile	= &omen_v1_legacy_thermal_params,
	.fan_profile		= &victus_s_fan_profile_params,
};

static const struct hp_wmi_board_params omen_v1_no_ec_board_params = {
	.thermal_profile	= &omen_v1_no_ec_thermal_params,
	.fan_profile		= &victus_s_fan_profile_params,
};

static const struct hp_wmi_board_params *active_board_params;

static const struct thermal_profile_params *hp_wmi_thermal_profile(void)
{
	if (!active_board_params)
		return NULL;

	return active_board_params->thermal_profile;
}

/* DMI board names of devices that should use the omen specific path for
 * thermal profiles.
 * This was obtained by taking a look in the windows omen command center
 * app and parsing a json file that they use to figure out what capabilities
 * the device should have.
 * A device is considered an omen if the DisplayName in that list contains
 * "OMEN", and it can use the thermal profile stuff if the "Feature" array
 * contains "PerformanceControl".
 */
static const char * const omen_thermal_profile_boards[] = {
	"84DA", "84DB", "84DC",
	"8572", "8573", "8574", "8575",
	"8600", "8601", "8602", "8603", "8604", "8605", "8606", "8607", "860A",
	"8746", "8747", "8748", "8749", "874A", "8786", "8787", "8788", "878A",
	"878B", "878C", "87B5",
	"886B", "886C", "88C8", "88CB", "88D1", "88D2", "88F4", "88F5", "88F6",
	"88F7", "88FD", "88FE", "88FF",
	"8900", "8901", "8902", "8912", "8917", "8918", "8949", "894A", "89EB",
	"8A15", "8A42", "8A43",
	"8BAD",
	"8C58",
	"8E41",
};

/* DMI Board names of Omen laptops that are specifically set to be thermal
 * profile version 0 by the Omen Command Center app, regardless of what
 * the get system design information WMI call returns
 */
static const char * const omen_thermal_profile_force_v0_boards[] = {
	"8607",
	"8746", "8747", "8748", "8749", "874A",
};

/* DMI board names of Omen laptops that have a thermal profile timer which will
 * cause the embedded controller to set the thermal profile back to
 * "balanced" when reaching zero.
 */
static const char * const omen_timed_thermal_profile_boards[] = {
	"8A15", "8A42",
	"8BAD",
};

/* DMI Board names of Victus 16-d laptops */
static const char * const victus_thermal_profile_boards[] = {
	"88F8",
	"8A25",
};

/* DMI board-specific feature data for Omen and Victus laptops. */
static const struct dmi_system_id hp_wmi_feature_boards[] __initconst = {
	{
		.matches = { DMI_MATCH(DMI_BOARD_NAME, "8902") },
		.driver_data = (void *)&omen_v1_legacy_board_params,
	},
	{
		.matches = { DMI_MATCH(DMI_BOARD_NAME, "8A3D") },
		.driver_data = (void *)&victus_s_board_params,
	},
	{
		.matches = { DMI_MATCH(DMI_BOARD_NAME, "8A44") },
		.driver_data = (void *)&omen_v1_legacy_board_params,
	},
	{
		.matches = { DMI_MATCH(DMI_BOARD_NAME, "8A4D") },
		.driver_data = (void *)&omen_v1_legacy_board_params,
	},
	{
		.matches = { DMI_MATCH(DMI_BOARD_NAME, "8BAA") },
		.driver_data = (void *)&omen_v1_board_params,
	},
	{
		.matches = { DMI_MATCH(DMI_BOARD_NAME, "8BA9") },
		.driver_data = (void *)&omen_v1_board_params,
	},
	{
		.matches = { DMI_MATCH(DMI_BOARD_NAME, "8BAB") },
		.driver_data = (void *)&omen_v1_board_params,
	},
	{
		.matches = { DMI_MATCH(DMI_BOARD_NAME, "8B2F") },
		.driver_data = (void *)&victus_s_board_params,
	},
	{
		.matches = { DMI_MATCH(DMI_BOARD_NAME, "8BB3") },
		.driver_data = (void *)&omen_v1_no_ec_board_params,
	},
	{
		.matches = { DMI_MATCH(DMI_BOARD_NAME, "8BBE") },
		.driver_data = (void *)&victus_s_board_params,
	},
	{
		.matches = { DMI_MATCH(DMI_BOARD_NAME, "8BC2") },
		.driver_data = (void *)&omen_v1_board_params,
	},
	{
		.matches = { DMI_MATCH(DMI_BOARD_NAME, "8BCA") },
		.driver_data = (void *)&omen_v1_board_params,
	},
	{
		.matches = { DMI_MATCH(DMI_BOARD_NAME, "8BCD") },
		.driver_data = (void *)&omen_v1_board_params,
	},
	{
		.matches = { DMI_MATCH(DMI_BOARD_NAME, "8BD4") },
		.driver_data = (void *)&victus_s_board_params,
	},
	{
		.matches = { DMI_MATCH(DMI_BOARD_NAME, "8BD5") },
		.driver_data = (void *)&victus_s_board_params,
	},
	{
		.matches = { DMI_MATCH(DMI_BOARD_NAME, "8C76") },
		.driver_data = (void *)&omen_v1_board_params,
	},
	{
		.matches = { DMI_MATCH(DMI_BOARD_NAME, "8C77") },
		.driver_data = (void *)&omen_v1_board_params,
	},
	{
		.matches = { DMI_MATCH(DMI_BOARD_NAME, "8C78") },
		.driver_data = (void *)&omen_v1_board_params,
	},
	{
		.matches = { DMI_MATCH(DMI_BOARD_NAME, "8C99") },
		.driver_data = (void *)&victus_s_board_params,
	},
	{
		.matches = { DMI_MATCH(DMI_BOARD_NAME, "8C9C") },
		.driver_data = (void *)&victus_s_board_params,
	},
	{
		.matches = { DMI_MATCH(DMI_BOARD_NAME, "8D26") },
		.driver_data = (void *)&omen_v1_legacy_board_params,
	},
	{
		.matches = { DMI_MATCH(DMI_BOARD_NAME, "8D41") },
		.driver_data = (void *)&omen_v1_no_ec_board_params,
	},
	{
		.matches = { DMI_MATCH(DMI_BOARD_NAME, "8D87") },
		.driver_data = (void *)&omen_v1_no_ec_board_params,
	},
	{
		.matches = { DMI_MATCH(DMI_BOARD_NAME, "8D88") },
		.driver_data = (void *)&omen_v1_no_ec_board_params,
	},
	{
		.matches = { DMI_MATCH(DMI_BOARD_NAME, "8DD6") },
		.driver_data = (void *)&omen_v1_no_ec_thermal_params,
	},
	{
		.matches = { DMI_MATCH(DMI_BOARD_NAME, "8E35") },
		.driver_data = (void *)&omen_v1_legacy_board_params,
	},
	{},
};

static bool is_victus_s_board;

enum hp_wmi_radio {
	HPWMI_WIFI	= 0x0,
	HPWMI_BLUETOOTH	= 0x1,
	HPWMI_WWAN	= 0x2,
	HPWMI_GPS	= 0x3,
};

enum hp_wmi_event_ids {
	HPWMI_DOCK_EVENT		= 0x01,
	HPWMI_PARK_HDD			= 0x02,
	HPWMI_SMART_ADAPTER		= 0x03,
	HPWMI_BEZEL_BUTTON		= 0x04,
	HPWMI_WIRELESS			= 0x05,
	HPWMI_CPU_BATTERY_THROTTLE	= 0x06,
	HPWMI_LOCK_SWITCH		= 0x07,
	HPWMI_LID_SWITCH		= 0x08,
	HPWMI_SCREEN_ROTATION		= 0x09,
	HPWMI_COOLSENSE_SYSTEM_MOBILE	= 0x0A,
	HPWMI_COOLSENSE_SYSTEM_HOT	= 0x0B,
	HPWMI_PROXIMITY_SENSOR		= 0x0C,
	HPWMI_BACKLIT_KB_BRIGHTNESS	= 0x0D,
	HPWMI_PEAKSHIFT_PERIOD		= 0x0F,
	HPWMI_BATTERY_CHARGE_PERIOD	= 0x10,
	HPWMI_SANITIZATION_MODE		= 0x17,
	HPWMI_CAMERA_TOGGLE		= 0x1A,
	HPWMI_FN_P_HOTKEY		= 0x1B,
	HPWMI_OMEN_KEY			= 0x1D,
	HPWMI_SMART_EXPERIENCE_APP	= 0x21,
};

/*
 * struct bios_args buffer is dynamically allocated.  New WMI command types
 * were introduced that exceeds 128-byte data size.  Changes to handle
 * the data size allocation scheme were kept in hp_wmi_perform_qurey function.
 */
struct bios_args {
	u32 signature;
	u32 command;
	u32 commandtype;
	u32 datasize;
	u8 data[];
};

enum hp_wmi_commandtype {
	HPWMI_DISPLAY_QUERY		= 0x01,
	HPWMI_HDDTEMP_QUERY		= 0x02,
	HPWMI_ALS_QUERY			= 0x03,
	HPWMI_HARDWARE_QUERY		= 0x04,
	HPWMI_WIRELESS_QUERY		= 0x05,
	HPWMI_BATTERY_QUERY		= 0x07,
	HPWMI_BIOS_QUERY		= 0x09,
	HPWMI_FEATURE_QUERY		= 0x0b,
	HPWMI_HOTKEY_QUERY		= 0x0c,
	HPWMI_FEATURE2_QUERY		= 0x0d,
	HPWMI_WIRELESS2_QUERY		= 0x1b,
	HPWMI_POSTCODEERROR_QUERY	= 0x2a,
	HPWMI_BATTERY_CHARGE_MODE	= 0x2b,
	HPWMI_SYSTEM_DEVICE_MODE	= 0x40,
	HPWMI_THERMAL_PROFILE_QUERY	= 0x4c,
	HPWMI_GRAPHICS_MUX_QUERY	= 0x52,
};

struct victus_power_limits {
	u8 pl1;
	u8 pl2;
	u8 pl4;
	u8 cpu_gpu_concurrent_limit;
};

struct victus_gpu_power_modes {
	u8 ctgp_enable;
	u8 ppab_enable;
	u8 dstate;
	u8 gpu_slowdown_temp;
};

enum hp_wmi_gm_commandtype {
	HPWMI_FAN_SPEED_GET_QUERY		= 0x11,
	HPWMI_SET_PERFORMANCE_MODE		= 0x1A,
	HPWMI_FAN_SPEED_MAX_GET_QUERY		= 0x26,
	HPWMI_FAN_SPEED_MAX_SET_QUERY		= 0x27,
	HPWMI_GET_SYSTEM_DESIGN_DATA		= 0x28,
	HPWMI_FAN_COUNT_GET_QUERY		= 0x10,
	HPWMI_GET_GPU_THERMAL_MODES_QUERY	= 0x21,
	HPWMI_SET_GPU_THERMAL_MODES_QUERY	= 0x22,
	HPWMI_SET_POWER_LIMITS_QUERY		= 0x29,
	HPWMI_GET_KEYBOARD_TYPE_QUERY		= 0x2b,
	HPWMI_VICTUS_S_FAN_SPEED_GET_QUERY	= 0x2D,
	HPWMI_VICTUS_S_FAN_SPEED_SET_QUERY	= 0x2E,
	HPWMI_VICTUS_S_GET_FAN_TABLE_QUERY	= 0x2F,
};

enum hp_wmi_backlight_commandtype {
	HPWMI_BACKLIGHT_COLOR_GET_QUERY		= 0x02,
	HPWMI_BACKLIGHT_COLOR_SET_QUERY		= 0x03,
	HPWMI_BACKLIGHT_BRIGHTNESS_GET_QUERY	= 0x04,
	HPWMI_BACKLIGHT_BRIGHTNESS_SET_QUERY	= 0x05,
	HPWMI_BACKLIGHT_SET_OFF_QUERY		= 0x64,
	HPWMI_BACKLIGHT_SET_ON_QUERY		= 0xE4,
};

enum hp_keyboard_type {
	HP_KEYBOARD_TYPE_NORMAL			= 0x0,
	HP_KEYBOARD_TYPE_FOURZONE_WITH_NUMPAD	= 0x1,
	HP_KEYBOARD_TYPE_FOURZONE_WITHOUT_NUMPAD	= 0x2,
	HP_KEYBOARD_TYPE_RGB_PER_KEY		= 0x3,
	HP_KEYBOARD_TYPE_SINGLEZONE_WITH_NUMPAD	= 0x4,
	HP_KEYBOARD_TYPE_SINGLEZONE_WITHOUT_NUMPAD	= 0x5,
};

enum hp_wmi_command {
	HPWMI_READ	= 0x01,
	HPWMI_WRITE	= 0x02,
	HPWMI_ODM	= 0x03,
	HPWMI_GM	= 0x20008,
	HPWMI_BACKLIGHT	= 0x20009,
};

enum hp_wmi_hardware_mask {
	HPWMI_DOCK_MASK		= 0x01,
	HPWMI_TABLET_MASK	= 0x04,
};

struct bios_return {
	u32 sigpass;
	u32 return_code;
};

enum hp_return_value {
	HPWMI_RET_WRONG_SIGNATURE	= 0x02,
	HPWMI_RET_UNKNOWN_COMMAND	= 0x03,
	HPWMI_RET_UNKNOWN_CMDTYPE	= 0x04,
	HPWMI_RET_INVALID_PARAMETERS	= 0x05,
};

enum hp_wireless2_bits {
	HPWMI_POWER_STATE	= 0x01,
	HPWMI_POWER_SOFT	= 0x02,
	HPWMI_POWER_BIOS	= 0x04,
	HPWMI_POWER_HARD	= 0x08,
	HPWMI_POWER_FW_OR_HW	= HPWMI_POWER_BIOS | HPWMI_POWER_HARD,
};

#define IS_HWBLOCKED(x) ((x & HPWMI_POWER_FW_OR_HW) != HPWMI_POWER_FW_OR_HW)
#define IS_SWBLOCKED(x) !(x & HPWMI_POWER_SOFT)

#if IS_REACHABLE(CONFIG_ACPI_BATTERY)
#define HPWMI_CHARGE_BEHAVIOURS \
	(BIT(POWER_SUPPLY_CHARGE_BEHAVIOUR_AUTO) | \
	 BIT(POWER_SUPPLY_CHARGE_BEHAVIOUR_INHIBIT_CHARGE) | \
	 BIT(POWER_SUPPLY_CHARGE_BEHAVIOUR_FORCE_DISCHARGE))

/*
 * SBCO reads the requested mode from bits 15:8 of the input value.
 * GBCO returns literal status values in bits 7:0.
 */
#define HPWMI_CHARGE_MODE_MASK			GENMASK(15, 8)
#define HPWMI_CHARGE_MODE_AUTO			0x00
#define HPWMI_CHARGE_MODE_FORCE_DISCHARGE	0x02
#define HPWMI_CHARGE_MODE_INHIBIT		0x05

#define HPWMI_CHARGE_MODE_READ_MASK		GENMASK(7, 0)
#define HPWMI_CHARGE_MODE_READ_AUTO		0x00
#define HPWMI_CHARGE_MODE_READ_CHARGING		0x01
#define HPWMI_CHARGE_MODE_READ_FORCE_DISCHARGE	0x02
#define HPWMI_CHARGE_MODE_READ_INHIBIT		0x04
#define HPWMI_CHARGE_MODE_READ_INHIBIT_SHPM	0x05
#define HPWMI_CHARGE_MODE_READ_INHIBIT_EXT	0x06
#endif

struct bios_rfkill2_device_state {
	u8 radio_type;
	u8 bus_type;
	u16 vendor_id;
	u16 product_id;
	u16 subsys_vendor_id;
	u16 subsys_product_id;
	u8 rfkill_id;
	u8 power;
	u8 unknown[4];
};

/* 7 devices fit into the 128 byte buffer */
#define HPWMI_MAX_RFKILL2_DEVICES	7

struct bios_rfkill2_state {
	u8 unknown[7];
	u8 count;
	u8 pad[8];
	struct bios_rfkill2_device_state device[HPWMI_MAX_RFKILL2_DEVICES];
};

static const struct key_entry hp_wmi_keymap[] = {
	{ KE_KEY, 0x02,    { KEY_BRIGHTNESSUP } },
	{ KE_KEY, 0x03,    { KEY_BRIGHTNESSDOWN } },
	{ KE_KEY, 0x270,   { KEY_MICMUTE } },
	{ KE_KEY, 0x20e6,  { KEY_PROG1 } },
	{ KE_KEY, 0x20e8,  { KEY_MEDIA } },
	{ KE_KEY, 0x2142,  { KEY_MEDIA } },
	{ KE_KEY, 0x213b,  { KEY_INFO } },
	{ KE_KEY, 0x2169,  { KEY_ROTATE_DISPLAY } },
	{ KE_KEY, 0x216a,  { KEY_SETUP } },
	{ KE_IGNORE, 0x21a4,  }, /* Win Lock On */
	{ KE_IGNORE, 0x121a4, }, /* Win Lock Off */
	{ KE_KEY, 0x21a5,  { KEY_PROG2 } }, /* HP Omen Key */
	{ KE_KEY, 0x21a7,  { KEY_FN_ESC } },
	{ KE_KEY, 0x21a8,  { KEY_PROG2 } }, /* HP Envy x360 programmable key */
	{ KE_KEY, 0x21a9,  { KEY_TOUCHPAD_OFF } },
	{ KE_KEY, 0x121a9, { KEY_TOUCHPAD_ON } },
	{ KE_KEY, 0x231b,  { KEY_HELP } },
	{ KE_IGNORE, 0x21ab, }, /* FnLock on */
	{ KE_IGNORE, 0x121ab, }, /* FnLock off */
	{ KE_IGNORE, 0x30021aa, }, /* kbd backlight: level 2 -> off */
	{ KE_IGNORE, 0x33221aa, }, /* kbd backlight: off -> level 1 */
	{ KE_IGNORE, 0x36421aa, }, /* kbd backlight: level 1 -> level 2*/
	{ KE_END, 0 }
};

/*
 * Mutex for the active_platform_profile variable,
 * see omen_powersource_event.
 */
static DEFINE_MUTEX(active_platform_profile_lock);

#define HP_KBD_MAX_ZONES	4
#define HP_KBD_NUM_COLORS	3

/*
 * Zone names for 4-zone keyboards (HP Omen/Victus), following the zoned
 * keyboard backlight naming scheme from Documentation/leds/leds-class.rst.
 * The WMI zone index to physical zone mapping matches the upstream patch
 * "hp-wmi: Add multicolor LED support for HP keyboard backlight" (v10).
 */
static const char * const hp_kbd_zone_names[HP_KBD_MAX_ZONES] = {
	[0] = "right",
	[1] = "middle",
	[2] = "left",
	[3] = "wasd",
};

struct hp_kbd_led_priv {
	int zone;			/* Zone index (0-3) */
	enum led_brightness last_brightness;  /* Brightness before turning off */
};

struct hp_mc_leds {
	struct led_classdev_mc devices[HP_KBD_MAX_ZONES];
	struct hp_kbd_led_priv priv[HP_KBD_MAX_ZONES];
};

static struct hp_mc_leds hp_multicolor_leds;

static struct input_dev *hp_wmi_input_dev;
static struct input_dev *camera_shutter_input_dev;
static struct platform_device *hp_wmi_platform_dev;
static struct device *platform_profile_device;
#if LINUX_VERSION_CODE < KERNEL_VERSION(6, 14, 0)
static struct platform_profile_handler platform_profile_handler;
#endif
static struct notifier_block platform_power_source_nb;
static enum platform_profile_option active_platform_profile;
static bool platform_profile_support;
static bool zero_insize_support;

static struct rfkill *wifi_rfkill;
static struct rfkill *bluetooth_rfkill;
static struct rfkill *wwan_rfkill;

struct rfkill2_device {
	u8 id;
	int num;
	struct rfkill *rfkill;
};

static int rfkill2_count;
static struct rfkill2_device rfkill2[HPWMI_MAX_RFKILL2_DEVICES];

/*
 * Chassis Types values were obtained from SMBIOS reference
 * specification version 3.00. A complete list of system enclosures
 * and chassis types is available on Table 17.
 */
static const char * const tablet_chassis_types[] = {
	"30", /* Tablet*/
	"31", /* Convertible */
	"32"  /* Detachable */
};

#if IS_REACHABLE(CONFIG_ACPI_BATTERY)
static const struct dmi_system_id hp_wmi_charge_control_quirks[] __initconst = {
	{
		/* HP Spectre x360 16-aa0xxx */
		.matches = {
			DMI_MATCH(DMI_BOARD_VENDOR, "HP"),
			DMI_MATCH(DMI_BOARD_NAME, "8C17"),
		},
	},
	{
		/* HP Victus 15 - EXPERIMENTAL board 8DCD */
		.matches = {
			DMI_MATCH(DMI_BOARD_VENDOR, "HP"),
			DMI_MATCH(DMI_BOARD_NAME, "8DCD"),
		},
	},
	{
		/* HP Spectre x360 14-eu0xxx */
		.matches = {
			DMI_MATCH(DMI_BOARD_VENDOR, "HP"),
			DMI_MATCH(DMI_BOARD_NAME, "8C15"),
		},
	},
	{}
};
#endif
