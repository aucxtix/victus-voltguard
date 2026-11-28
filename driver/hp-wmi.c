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
