// SPDX-License-Identifier: GPL-2.0-or-later
// Lightweight Windows WMI bridge for HP BIOS 0x2B (GBCC/SBCC) & ACPI battery telemetry.
// Compiles cleanly on Windows 10/11 using built-in .NET Framework 4.x csc.exe (zero extra SDKs).

using System;
using System.Globalization;
using System.Management;
using System.Runtime.InteropServices;
using System.Text;

namespace VictusVoltGuard
{
    internal static class NativeMethods
    {
        [StructLayout(LayoutKind.Sequential)]
        internal struct SYSTEM_POWER_STATUS
        {
            public byte ACLineStatus;
            public byte BatteryFlag;
            public byte BatteryLifePercent;
            public byte SystemStatusFlag;
            public uint BatteryLifeTime;
            public uint BatteryFullLifeTime;
        }

        [DllImport("kernel32.dll", SetLastError = true)]
        [return: MarshalAs(UnmanagedType.Bool)]
        internal static extern bool GetSystemPowerStatus(out SYSTEM_POWER_STATUS lpSystemPowerStatus);
    }

    internal static class Program
    {
        private const string WmiScope = @"\\.\root\wmi";
        private const string CimScope = @"\\.\root\cimv2";
        private const uint CmdRead = 1;
        private const uint CmdWrite = 2;
        private const uint CmdTypeChargeControl = 0x2B;
        private const uint ErrInvalidParams = 5;
        private static readonly byte[] SignSecu = { (byte)'S', (byte)'E', (byte)'C', (byte)'U' };

        private static int Main(string[] args)
        {
            if (args.Length == 0)
            {
                Console.Error.WriteLine("Usage: VictusWmiBridge.exe <status|set-mode <auto|inhibit-charge|force-discharge>>");
                return 2;
            }

            try
            {
                switch (args[0])
                {
                    case "status":
                        return PrintStatusJson();
                    case "set-mode":
                        if (args.Length < 2)
                        {
                            Console.Error.WriteLine("Missing mode argument.");
                            return 2;
                        }
                        return SetChargeMode(args[1]);
                    default:
                        Console.Error.WriteLine("Unknown command: " + args[0]);
                        return 2;
                }
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine(ex.Message);
                return 1;
            }
        }

        private static ManagementObject GetFirstObject(string scopePath, string className)
        {
            try
            {
                using (var searcher = new ManagementObjectSearcher(scopePath, "SELECT * FROM " + className))
                {
                    foreach (ManagementObject obj in searcher.Get())
                    {
                        return obj;
                    }
                }
            }
            catch (ManagementException)
            {
                return null;
            }
            catch (COMException)
            {
                return null;
            }
            return null;
        }

        private static string GetStringProp(ManagementObject obj, string name)
        {
            if (obj == null) return null;
            object val = obj[name];
            return val == null ? null : val.ToString().Trim();
        }

        private static long? GetIntProp(ManagementObject obj, string name)
        {
            if (obj == null) return null;
            object val = obj[name];
            if (val == null) return null;
            return Convert.ToInt64(val, CultureInfo.InvariantCulture);
        }

        private static bool? GetBoolProp(ManagementObject obj, string name)
        {
            if (obj == null) return null;
            object val = obj[name];
            if (val == null) return null;
            return Convert.ToBoolean(val, CultureInfo.InvariantCulture);
        }

        private static string MapReportedMode(byte code)
        {
            switch (code)
            {
                case 0x00:
                case 0x01:
                    return "auto";
                case 0x02:
                    return "force-discharge";
                case 0x04:
                case 0x05:
                case 0x06:
                    return "inhibit-charge";
                default:
                    return "unknown(" + code + ")";
            }
        }

        private static bool TryCallHpWmi(uint command, byte[] data, string methodName, out byte[] replyData, out uint returnCode, out string error)
        {
            replyData = null;
            returnCode = 0;
            error = null;

            var scope = new ManagementScope(WmiScope);
            scope.Connect();

            ManagementObject target = null;
            using (var searcher = new ManagementObjectSearcher(scope, new ObjectQuery("SELECT * FROM hpqBIntM")))
            {
                foreach (ManagementObject obj in searcher.Get())
                {
                    target = obj;
                    break;
                }
            }

            if (target == null)
            {
                error = "hpqBIntM WMI interface not found";
                return false;
            }

            using (target)
            using (var inDataClass = new ManagementClass(scope, new ManagementPath("hpqBDataIn"), null))
            using (ManagementObject request = inDataClass.CreateInstance())
            using (ManagementBaseObject inParams = target.GetMethodParameters(methodName))
            {
                request["Sign"] = SignSecu;
                request["Command"] = command;
                request["CommandType"] = CmdTypeChargeControl;
                request["Size"] = (uint)(data != null ? data.Length : 0);
                if (data != null && data.Length > 0)
                {
                    request["hpqBData"] = data;
                }

                inParams["InData"] = request;
                using (ManagementBaseObject outParams = target.InvokeMethod(methodName, inParams, null))
                {
                    var outData = outParams["OutData"] as ManagementBaseObject;
                    if (outData == null)
                    {
                        error = "Missing OutData from " + methodName;
                        return false;
                    }
                    returnCode = Convert.ToUInt32(outData["rwReturnCode"], CultureInfo.InvariantCulture);
                    if (returnCode != 0)
                    {
                        error = "BIOS return code " + returnCode;
                        return false;
                    }
                    if (methodName == "hpqBIOSInt4")
                    {
                        replyData = outData["Data"] as byte[];
                    }
                    return true;
                }
            }
        }

        private static bool TryReadChargeMode(out string mode, out string error)
        {
            mode = null;
            byte[] reply;
            uint code;
            if (!TryCallHpWmi(CmdRead, new byte[4], "hpqBIOSInt4", out reply, out code, out error))
            {
                if (code == ErrInvalidParams)
                {
                    if (!TryCallHpWmi(CmdRead, new byte[0], "hpqBIOSInt4", out reply, out code, out error))
                        return false;
                }
                else
                {
                    return false;
                }
            }

            if (reply == null || reply.Length == 0)
            {
                error = "Empty GBCC reply";
                return false;
            }
            mode = MapReportedMode(reply[0]);
            return true;
        }

        private static int SetChargeMode(string modeName)
        {
            byte modeByte;
            switch (modeName)
            {
                case "auto":
                    modeByte = 0x00;
                    break;
                case "force-discharge":
                    modeByte = 0x02;
                    break;
                case "inhibit-charge":
                    modeByte = 0x05;
                    break;
                default:
                    Console.Error.WriteLine("Unsupported mode: " + modeName);
                    return 2;
            }

            byte[] payload = { 0x00, modeByte, 0x00, 0x00 };
            byte[] reply;
            uint code;
            string error;
            if (!TryCallHpWmi(CmdWrite, payload, "hpqBIOSInt0", out reply, out code, out error))
            {
                Console.Error.WriteLine("Failed to set HP WMI charge mode: " + error);
                return 1;
            }
            Console.WriteLine("OK:" + modeName);
            return 0;
        }

        private static string JsonString(string s)
        {
            if (s == null) return "null";
            var sb = new StringBuilder("\"");
            foreach (char c in s)
            {
                switch (c)
                {
                    case '\\': sb.Append("\\\\"); break;
                    case '"': sb.Append("\\\""); break;
                    case '\n': sb.Append("\\n"); break;
                    case '\r': sb.Append("\\r"); break;
                    case '\t': sb.Append("\\t"); break;
                    default:
                        if (c < 32)
                            sb.AppendFormat("\\u{0:X4}", (int)c);
                        else
                            sb.Append(c);
                        break;
                }
            }
            sb.Append("\"");
            return sb.ToString();
        }

        private static int PrintStatusJson()
        {
            NativeMethods.SYSTEM_POWER_STATUS sps;
            bool hasSps = NativeMethods.GetSystemPowerStatus(out sps);

            string boardVendor = null;
            string boardName = null;
            string productName = null;
            string biosVersion = null;

            using (ManagementObject bb = GetFirstObject(CimScope, "Win32_BaseBoard"))
            {
                boardVendor = GetStringProp(bb, "Manufacturer");
                boardName = GetStringProp(bb, "Product");
            }
            using (ManagementObject cs = GetFirstObject(CimScope, "Win32_ComputerSystem"))
            {
                productName = GetStringProp(cs, "Model");
            }
            using (ManagementObject bios = GetFirstObject(CimScope, "Win32_BIOS"))
            {
                biosVersion = GetStringProp(bios, "SMBIOSBIOSVersion");
            }

            int? capacity = null;
            bool? acOnline = null;
            if (hasSps)
            {
                if (sps.BatteryLifePercent <= 100)
                    capacity = sps.BatteryLifePercent;
                if (sps.ACLineStatus == 0) acOnline = false;
                else if (sps.ACLineStatus == 1) acOnline = true;
            }

            string batStatus = "Unknown";
            double? powerNowW = null;
            double? voltageV = null;
            using (ManagementObject bs = GetFirstObject(WmiScope, "BatteryStatus"))
            {
                if (bs != null)
                {
                    bool charging = GetBoolProp(bs, "Charging") == true;
                    bool discharging = GetBoolProp(bs, "Discharging") == true;
                    bool powerOnline = GetBoolProp(bs, "PowerOnline") == true;
                    if (charging) batStatus = "Charging";
                    else if (discharging) batStatus = "Discharging";
                    else if (powerOnline) batStatus = "Not charging";

                    long? mv = GetIntProp(bs, "Voltage");
                    if (mv.HasValue && mv.Value > 0)
                        voltageV = Math.Round(mv.Value / 1000.0, 2);

                    long? cRate = GetIntProp(bs, "ChargeRate");
                    long? dRate = GetIntProp(bs, "DischargeRate");
                    long activeMw = 0;
                    if (cRate.HasValue && cRate.Value != int.MinValue)
                        activeMw = Math.Max(activeMw, Math.Abs(cRate.Value));
                    if (dRate.HasValue && dRate.Value != int.MinValue)
                        activeMw = Math.Max(activeMw, Math.Abs(dRate.Value));
                    if (cRate.HasValue || dRate.HasValue)
                        powerNowW = Math.Round(activeMw / 1000.0, 2);
                }
            }

            double? healthPct = null;
            using (ManagementObject fullObj = GetFirstObject(WmiScope, "BatteryFullChargedCapacity"))
            using (ManagementObject staticObj = GetFirstObject(WmiScope, "BatteryStaticData"))
            {
                long? fullCap = GetIntProp(fullObj, "FullChargedCapacity");
                long? designCap = GetIntProp(staticObj, "DesignedCapacity");
                if (fullCap.HasValue && designCap.HasValue && designCap.Value > 0 && fullCap.Value > 0)
                {
                    healthPct = Math.Round(Math.Min(100.0, (double)fullCap.Value / designCap.Value * 100.0), 1);
                }
            }

            long? cycleCount = null;
            using (ManagementObject cycObj = GetFirstObject(WmiScope, "BatteryCycleCount"))
            {
                long? cyc = GetIntProp(cycObj, "CycleCount");
                if (cyc.HasValue && cyc.Value >= 0) cycleCount = cyc.Value;
            }

            string currentBehaviour;
            string wmiError;
            bool wmiReady = TryReadChargeMode(out currentBehaviour, out wmiError);
            if (!wmiReady)
            {
                currentBehaviour = null;
            }

            var inv = CultureInfo.InvariantCulture;
            var sb = new StringBuilder();
            sb.Append("{");
            sb.Append("\"board_vendor\":").Append(JsonString(boardVendor ?? "Unknown")).Append(",");
            sb.Append("\"board_name\":").Append(JsonString(boardName ?? "Unknown")).Append(",");
            sb.Append("\"product_name\":").Append(JsonString(productName ?? "Unknown")).Append(",");
            sb.Append("\"bios_version\":").Append(JsonString(biosVersion ?? "Unknown")).Append(",");
            sb.Append("\"wmi_ready\":").Append(wmiReady ? "true" : "false").Append(",");
            sb.Append("\"wmi_error\":").Append(JsonString(wmiError)).Append(",");
            sb.Append("\"current_behaviour\":").Append(JsonString(currentBehaviour)).Append(",");
            sb.Append("\"capacity\":").Append(capacity.HasValue ? capacity.Value.ToString(inv) : "null").Append(",");
            sb.Append("\"ac_online\":").Append(acOnline.HasValue ? (acOnline.Value ? "true" : "false") : "null").Append(",");
            sb.Append("\"battery_status\":").Append(JsonString(batStatus)).Append(",");
            sb.Append("\"power_now_w\":").Append(powerNowW.HasValue ? powerNowW.Value.ToString(inv) : "null").Append(",");
            sb.Append("\"battery_voltage_v\":").Append(voltageV.HasValue ? voltageV.Value.ToString(inv) : "null").Append(",");
            sb.Append("\"battery_health_pct\":").Append(healthPct.HasValue ? healthPct.Value.ToString(inv) : "null").Append(",");
            sb.Append("\"cycle_count\":").Append(cycleCount.HasValue ? cycleCount.Value.ToString(inv) : "null");
            sb.Append("}");
            Console.WriteLine(sb.ToString());
            return 0;
        }
    }
}
