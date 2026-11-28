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

#define DEVICE_MODE_TABLET	0x06

#define CPU_FAN 0
#define GPU_FAN 1

enum pwm_modes {
	PWM_MODE_MAX		= 0,
	PWM_MODE_MANUAL		= 1,
	PWM_MODE_AUTO		= 2,
};

struct hp_wmi_hwmon_priv {
	struct mutex lock;	/* protects mode, pwm */
	u8 min_rpm;
	u8 max_rpm;
	u8 mode;
	u8 cpu_pwm;
	u8 gpu_pwm;
	struct delayed_work keep_alive_dwork;
};

struct victus_s_fan_table_header {
	u8 num_fans;
	u8 unknown;
} __packed;

struct victus_s_fan_table_entry {
	u8 cpu_rpm;
	u8 gpu_rpm;
	u8 noise_db;
} __packed;

struct victus_s_fan_table {
	struct victus_s_fan_table_header header;
	struct victus_s_fan_table_entry entries[];
} __packed;

/*
 * 90s delay to prevent the firmware from resetting fan mode after fixed
 * 120s timeout
 */
#define KEEP_ALIVE_DELAY_SECS     90

static inline u8 rpm_to_pwm(u8 rpm, struct hp_wmi_hwmon_priv *priv)
{
	return fixp_linear_interpolate(0, 0, priv->max_rpm, U8_MAX,
				       clamp_val(rpm, 0, priv->max_rpm));
}

static inline u8 pwm_to_rpm(u8 pwm, struct hp_wmi_hwmon_priv *priv)
{
	return fixp_linear_interpolate(0, 0, U8_MAX, priv->max_rpm,
				       clamp_val(pwm, 0, U8_MAX));
}

/* map output size to the corresponding WMI method id */
static inline int encode_outsize_for_pvsz(int outsize)
{
	if (outsize > 4096)
		return -EINVAL;
	if (outsize > 1024)
		return 5;
	if (outsize > 128)
		return 4;
	if (outsize > 4)
		return 3;
	if (outsize > 0)
		return 2;
	return 1;
}

/*
 * hp_wmi_perform_query
 *
 * query:	The commandtype (enum hp_wmi_commandtype)
 * write:	The command (enum hp_wmi_command)
 * buffer:	Buffer used as input and/or output
 * insize:	Size of input buffer
 * outsize:	Size of output buffer
 *
 * returns zero on success
 *         an HP WMI query specific error code (which is positive)
 *         -EINVAL if the query was not successful at all
 *         -EINVAL if the output buffer size exceeds buffersize
 *
 * Note: The buffersize must at least be the maximum of the input and output
 *       size. E.g. Battery info query is defined to have 1 byte input
 *       and 128 byte output. The caller would do:
 *       buffer = kzalloc(128, GFP_KERNEL);
 *       ret = hp_wmi_perform_query(HPWMI_BATTERY_QUERY, HPWMI_READ, buffer, 1, 128)
 */
static int hp_wmi_perform_query(int query, enum hp_wmi_command command,
				void *buffer, int insize, int outsize)
{
	struct acpi_buffer input, output = { ACPI_ALLOCATE_BUFFER, NULL };
	struct bios_return *bios_return;
	union acpi_object *obj = NULL;
	struct bios_args *args = NULL;
	int mid, actual_insize, actual_outsize;
	size_t bios_args_size;
	int ret;

	mid = encode_outsize_for_pvsz(outsize);
	if (WARN_ON(mid < 0))
		return mid;

	actual_insize = max(insize, 128);
	bios_args_size = struct_size(args, data, actual_insize);
	args = kmalloc(bios_args_size, GFP_KERNEL);
	if (!args)
		return -ENOMEM;

	input.length = bios_args_size;
	input.pointer = args;

	args->signature = 0x55434553;
	args->command = command;
	args->commandtype = query;
	args->datasize = insize;
	memcpy(args->data, buffer, flex_array_size(args, data, insize));

	ret = wmi_evaluate_method(HPWMI_BIOS_GUID, 0, mid, &input, &output);
	if (ret)
		goto out_free;

	obj = output.pointer;
	if (!obj) {
		ret = -EINVAL;
		goto out_free;
	}

	if (obj->type != ACPI_TYPE_BUFFER) {
		pr_warn("query 0x%x returned an invalid object 0x%x\n", query, ret);
		ret = -EINVAL;
		goto out_free;
	}

	bios_return = (struct bios_return *)obj->buffer.pointer;
	ret = bios_return->return_code;

	if (ret) {
		if (ret != HPWMI_RET_UNKNOWN_COMMAND &&
		    ret != HPWMI_RET_UNKNOWN_CMDTYPE)
			pr_warn("query 0x%x returned error 0x%x\n", query, ret);
		goto out_free;
	}

	/* Ignore output data of zero size */
	if (!outsize)
		goto out_free;

	actual_outsize = min(outsize, (int)(obj->buffer.length - sizeof(*bios_return)));
	memcpy(buffer, obj->buffer.pointer + sizeof(*bios_return), actual_outsize);
	memset(buffer + actual_outsize, 0, outsize - actual_outsize);

out_free:
	kfree(obj);
	kfree(args);
	return ret;
}

/*
 * Calling this hp_wmi_get_fan_count_userdefine_trigger function also enables
 * and/or maintains the laptop in user defined thermal and fan states, instead
 * of using a fallback state. After a 120 seconds timeout however, the laptop
 * goes back to its fallback state.
 */
static int hp_wmi_get_fan_count_userdefine_trigger(void)
{
	u8 fan_data[4] = {};
	int ret;

	ret = hp_wmi_perform_query(HPWMI_FAN_COUNT_GET_QUERY, HPWMI_GM,
				   &fan_data, sizeof(u8),
				   sizeof(fan_data));
	if (ret != 0)
		return -EINVAL;

	return fan_data[0]; /* Others bytes aren't providing fan count */
}

static int hp_wmi_get_fan_speed(int fan)
{
	u8 fsh, fsl;
	char fan_data[4] = { fan, 0, 0, 0 };

	int ret = hp_wmi_perform_query(HPWMI_FAN_SPEED_GET_QUERY, HPWMI_GM,
				       &fan_data, sizeof(char),
				       sizeof(fan_data));

	if (ret != 0)
		return -EINVAL;

	fsh = fan_data[2];
	fsl = fan_data[3];

	return (fsh << 8) | fsl;
}

static int hp_wmi_get_fan_speed_victus_s(int fan)
{
	u8 fan_data[128] = {};
	int ret;

	if (fan < 0 || fan >= sizeof(fan_data))
		return -EINVAL;

	ret = hp_wmi_perform_query(HPWMI_VICTUS_S_FAN_SPEED_GET_QUERY,
				   HPWMI_GM, &fan_data, sizeof(u8),
				   sizeof(fan_data));
	if (ret != 0)
		return -EINVAL;

	return fan_data[fan] * 100;
}

static int hp_wmi_read_int(int query)
{
	int val = 0, ret;

	ret = hp_wmi_perform_query(query, HPWMI_READ, &val,
				   zero_if_sup(val), sizeof(val));

	if (ret)
		return ret < 0 ? ret : -EINVAL;

	return val;
}

#if IS_REACHABLE(CONFIG_ACPI_BATTERY)
/* Protects hp_wmi_charge_behaviour */
static DEFINE_MUTEX(hp_wmi_charge_lock);
static enum power_supply_charge_behaviour hp_wmi_charge_behaviour =
	POWER_SUPPLY_CHARGE_BEHAVIOUR_AUTO;

static int hp_wmi_charge_mode_to_behaviour(int mode,
					   enum power_supply_charge_behaviour *behaviour)
{
	switch (mode) {
	case HPWMI_CHARGE_MODE_READ_AUTO:
	case HPWMI_CHARGE_MODE_READ_CHARGING:
		/*
		 * GBCO 0x01 reports active charging, rather than a separate
		 * charge policy. Treat it as automatic charging.
		 */
		*behaviour = POWER_SUPPLY_CHARGE_BEHAVIOUR_AUTO;
		return 0;
	case HPWMI_CHARGE_MODE_READ_FORCE_DISCHARGE:
		/*
		 * Firmware also returns 0x02 while running on battery alone.
		 * Treat it as force-discharge so a persisted AC policy is not
		 * lost across reboot.
		 */
		*behaviour = POWER_SUPPLY_CHARGE_BEHAVIOUR_FORCE_DISCHARGE;
		return 0;
	case HPWMI_CHARGE_MODE_READ_INHIBIT:
	case HPWMI_CHARGE_MODE_READ_INHIBIT_SHPM:
	case HPWMI_CHARGE_MODE_READ_INHIBIT_EXT:
		*behaviour = POWER_SUPPLY_CHARGE_BEHAVIOUR_INHIBIT_CHARGE;
		return 0;
	default:
		return -EINVAL;
	}
}

static int hp_wmi_charge_mode_read(void)
{
	int val = 0, ret;

	ret = hp_wmi_perform_query(HPWMI_BATTERY_CHARGE_MODE, HPWMI_READ,
				   &val, zero_if_sup(val), sizeof(val));
	if (ret < 0)
		return ret;
	if (ret > 0)
		return -EINVAL;

	return FIELD_GET(HPWMI_CHARGE_MODE_READ_MASK, val);
}

static int hp_wmi_charge_mode_write(u32 mode)
{
	int ret;

	mode = FIELD_PREP(HPWMI_CHARGE_MODE_MASK, mode);
	ret = hp_wmi_perform_query(HPWMI_BATTERY_CHARGE_MODE, HPWMI_WRITE,
				   &mode, sizeof(mode), 0);
	if (ret < 0)
		return ret;
	if (ret > 0)
		return -EINVAL;

	return 0;
}

static int hp_wmi_charge_set_behaviour(enum power_supply_charge_behaviour behaviour)
{
	int ret;

	guard(mutex)(&hp_wmi_charge_lock);

	switch (behaviour) {
	case POWER_SUPPLY_CHARGE_BEHAVIOUR_AUTO:
		ret = hp_wmi_charge_mode_write(HPWMI_CHARGE_MODE_AUTO);
		break;
	case POWER_SUPPLY_CHARGE_BEHAVIOUR_INHIBIT_CHARGE:
		ret = hp_wmi_charge_mode_write(HPWMI_CHARGE_MODE_INHIBIT);
		break;
	case POWER_SUPPLY_CHARGE_BEHAVIOUR_FORCE_DISCHARGE:
		ret = hp_wmi_charge_mode_write(HPWMI_CHARGE_MODE_FORCE_DISCHARGE);
		break;
	default:
		return -EINVAL;
	}

	if (ret)
		return ret;

	hp_wmi_charge_behaviour = behaviour;

	return 0;
}

static int hp_wmi_charge_get_property(struct power_supply *psy,
				      const struct power_supply_ext *ext,
				      void *data,
				      enum power_supply_property psp,
				      union power_supply_propval *val)
{
	if (psp != POWER_SUPPLY_PROP_CHARGE_BEHAVIOUR)
		return -EINVAL;

	guard(mutex)(&hp_wmi_charge_lock);
	val->intval = hp_wmi_charge_behaviour;

	return 0;
}

static int hp_wmi_charge_set_property(struct power_supply *psy,
				      const struct power_supply_ext *ext,
				      void *data,
				      enum power_supply_property psp,
				      const union power_supply_propval *val)
{
	if (psp != POWER_SUPPLY_PROP_CHARGE_BEHAVIOUR)
		return -EINVAL;

	return hp_wmi_charge_set_behaviour(val->intval);
}

static int hp_wmi_charge_property_is_writeable(struct power_supply *psy,
					       const struct power_supply_ext *ext,
					       void *data,
					       enum power_supply_property psp)
{
	return psp == POWER_SUPPLY_PROP_CHARGE_BEHAVIOUR;
}

static const enum power_supply_property hp_wmi_charge_properties[] = {
	POWER_SUPPLY_PROP_CHARGE_BEHAVIOUR,
};

static const struct power_supply_ext hp_wmi_charge_extension = {
	.name			= "hp-wmi-charge-control",
	.properties		= hp_wmi_charge_properties,
	.num_properties		= ARRAY_SIZE(hp_wmi_charge_properties),
	.charge_behaviours	= HPWMI_CHARGE_BEHAVIOURS,
	.get_property		= hp_wmi_charge_get_property,
	.set_property		= hp_wmi_charge_set_property,
	.property_is_writeable	= hp_wmi_charge_property_is_writeable,
};

static int hp_wmi_charge_add_battery(struct power_supply *battery,
				     struct acpi_battery_hook *hook)
{
	return power_supply_register_extension(battery, &hp_wmi_charge_extension,
					       &hp_wmi_platform_dev->dev, NULL);
}

static int hp_wmi_charge_remove_battery(struct power_supply *battery,
					struct acpi_battery_hook *hook)
{
	power_supply_unregister_extension(battery, &hp_wmi_charge_extension);
	return 0;
}

static struct acpi_battery_hook hp_wmi_charge_battery_hook = {
	.name			= "HP WMI charge control",
	.add_battery		= hp_wmi_charge_add_battery,
	.remove_battery		= hp_wmi_charge_remove_battery,
};

static int __init hp_wmi_charge_control_setup(struct device *dev)
{
	enum power_supply_charge_behaviour behaviour;
	int ret;

	if (!dmi_check_system(hp_wmi_charge_control_quirks))
		return 0;

	/*
	 * Firmware retains inhibit across reboot, so seed from GBCO rather
	 * than assuming auto.
	 */
	ret = hp_wmi_charge_mode_read();
	if (ret < 0)
		return 0;

	ret = hp_wmi_charge_mode_to_behaviour(ret, &behaviour);
	if (ret)
		return 0;

	scoped_guard(mutex, &hp_wmi_charge_lock)
		hp_wmi_charge_behaviour = behaviour;

	return devm_battery_hook_register(dev, &hp_wmi_charge_battery_hook);
}
#else
static int __init hp_wmi_charge_control_setup(struct device *dev)
{
	return 0;
}
#endif

static int hp_wmi_get_dock_state(void)
{
	int state = hp_wmi_read_int(HPWMI_HARDWARE_QUERY);

	if (state < 0)
		return state;

	return !!(state & HPWMI_DOCK_MASK);
}

static int hp_wmi_get_tablet_mode(void)
{
	char system_device_mode[4] = { 0 };
	const char *chassis_type;
	bool tablet_found;
	int ret;

	chassis_type = dmi_get_system_info(DMI_CHASSIS_TYPE);
	if (!chassis_type)
		return -ENODEV;

