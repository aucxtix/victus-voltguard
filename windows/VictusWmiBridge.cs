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
            using (var searcher = new ManagementObjectSearcher(scopePath, "SELECT * FROM " + className))
            {
                foreach (ManagementObject obj in searcher.Get())
                {
                    return obj;
                }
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
