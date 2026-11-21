# Shared by bssid.ps1 (read-only check) and P24 (move to another access point).
# Windows WLAN API (wlanapi.dll) through Add-Type: netsh cannot connect to a chosen BSSID,
# and its BSSID listing changes with the Windows language.
#   [NetDoc.Wlan]::Open() / Close(h)
#   [NetDoc.Wlan]::Interfaces(h)          Guid, Desc, State (1 = connected)
#   [NetDoc.Wlan]::Current(h, guid)       Profile, Ssid, Bssid, Quality, Phy, RxKbps, TxKbps (null if not connected)
#   [NetDoc.Wlan]::Scan(h, guid)          ask the driver for a fresh scan (results arrive in about 4 s)
#   [NetDoc.Wlan]::BssList(h, guid)       every access point seen: Ssid, Bssid, Rssi, Quality, FreqKhz, Phy, BssType
#   [NetDoc.Wlan]::Connect(h, guid, profile, bssid)   connect with a saved profile; bssid '' = let Windows choose
#   [NetDoc.Wlan]::Profiles(h, guid)      names of the saved Wi-Fi profiles (any Windows language)
#   Select-WlanInterface h want           the interface with that GUID, else the connected one, else the first
# Struct offsets follow wlanapi.h (x64 and x86 are the same for these structs).
if (-not ('NetDoc.Wlan' -as [type])) {
Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
namespace NetDoc {
public class WlanIface { public Guid Guid { get; set; } public string Desc { get; set; } public int State { get; set; } }
public class WlanConn {
    public int State { get; set; } public string Profile { get; set; } public string Ssid { get; set; }
    public string Bssid { get; set; } public int Quality { get; set; } public int Phy { get; set; }
    public int RxKbps { get; set; } public int TxKbps { get; set; }
}
public class WlanBss {
    public string Ssid { get; set; } public string Bssid { get; set; } public int Rssi { get; set; }
    public int Quality { get; set; } public int FreqKhz { get; set; } public int Phy { get; set; } public int BssType { get; set; }
    public string Ies { get; set; }                          // raw information elements (base64), only when asked
}
public static class Wlan {
    [DllImport("wlanapi.dll")] static extern int WlanOpenHandle(uint ver, IntPtr res, out uint neg, out IntPtr h);
    [DllImport("wlanapi.dll")] static extern int WlanCloseHandle(IntPtr h, IntPtr res);
    [DllImport("wlanapi.dll")] static extern void WlanFreeMemory(IntPtr p);
    [DllImport("wlanapi.dll")] static extern int WlanEnumInterfaces(IntPtr h, IntPtr res, out IntPtr list);
    [DllImport("wlanapi.dll")] static extern int WlanScan(IntPtr h, ref Guid g, IntPtr ssid, IntPtr ie, IntPtr res);
    [DllImport("wlanapi.dll")] static extern int WlanGetNetworkBssList(IntPtr h, ref Guid g, IntPtr ssid, int bssType,
        bool secOnly, IntPtr res, out IntPtr list);
    [DllImport("wlanapi.dll")] static extern int WlanQueryInterface(IntPtr h, ref Guid g, int op, IntPtr res,
        out int size, out IntPtr data, out int valueType);
    [DllImport("wlanapi.dll")] static extern int WlanConnect(IntPtr h, ref Guid g, ref ConnParams p, IntPtr res);
    [DllImport("wlanapi.dll")] static extern int WlanGetProfileList(IntPtr h, ref Guid g, IntPtr res, out IntPtr list);

    [StructLayout(LayoutKind.Sequential)]
    struct ConnParams {
        public int Mode;                                     // 0 = wlan_connection_mode_profile
        [MarshalAs(UnmanagedType.LPWStr)] public string Profile;
        public IntPtr Ssid;
        public IntPtr Bssids;                                // DOT11_BSSID_LIST (desired access point)
        public int BssType;                                  // 1 = infrastructure
        public int Flags;
    }

    static void Check(int rc, string what) {
        if (rc != 0) throw new System.ComponentModel.Win32Exception(rc, what + " failed (" + rc + ")");
    }
    static string Mac(IntPtr p) {
        byte[] b = new byte[6]; Marshal.Copy(p, b, 0, 6);
        return BitConverter.ToString(b).Replace("-", ":").ToLowerInvariant();
    }
    static string Ssid(IntPtr p) {
        int n = Marshal.ReadInt32(p); if (n < 0 || n > 32) n = 0;
        byte[] b = new byte[n]; Marshal.Copy(IntPtr.Add(p, 4), b, 0, n);
        return Encoding.UTF8.GetString(b);
    }
    public static IntPtr Open() { uint neg; IntPtr h; Check(WlanOpenHandle(2, IntPtr.Zero, out neg, out h), "WlanOpenHandle"); return h; }
    public static void Close(IntPtr h) { WlanCloseHandle(h, IntPtr.Zero); }

    public static List<WlanIface> Interfaces(IntPtr h) {
        IntPtr list; Check(WlanEnumInterfaces(h, IntPtr.Zero, out list), "WlanEnumInterfaces");
        List<WlanIface> r = new List<WlanIface>();
        try {
            int n = Marshal.ReadInt32(list);
            for (int i = 0; i < n; i++) {                    // WLAN_INTERFACE_INFO: GUID 16 + WCHAR[256] + state = 532
                IntPtr e = IntPtr.Add(list, 8 + i * 532);
                byte[] gb = new byte[16]; Marshal.Copy(e, gb, 0, 16);
                WlanIface x = new WlanIface(); x.Guid = new Guid(gb);
                x.Desc = Marshal.PtrToStringUni(IntPtr.Add(e, 16)); x.State = Marshal.ReadInt32(e, 528);
                r.Add(x);
            }
        } finally { WlanFreeMemory(list); }
        return r;
    }

    public static WlanConn Current(IntPtr h, Guid g) {
        int size, vt; IntPtr d;
        if (WlanQueryInterface(h, ref g, 7, IntPtr.Zero, out size, out d, out vt) != 0) return null;  // 7 = current_connection
        try {
            IntPtr a = IntPtr.Add(d, 520);                   // WLAN_ASSOCIATION_ATTRIBUTES after state, mode, WCHAR[256]
            WlanConn c = new WlanConn();
            c.State = Marshal.ReadInt32(d); c.Profile = Marshal.PtrToStringUni(IntPtr.Add(d, 8));
            c.Ssid = Ssid(a); c.Bssid = Mac(IntPtr.Add(a, 40)); c.Phy = Marshal.ReadInt32(a, 48);
            c.Quality = Marshal.ReadInt32(a, 56); c.RxKbps = Marshal.ReadInt32(a, 60); c.TxKbps = Marshal.ReadInt32(a, 64);
            return c;
        } finally { WlanFreeMemory(d); }
    }

    public static void Scan(IntPtr h, Guid g) { Check(WlanScan(h, ref g, IntPtr.Zero, IntPtr.Zero, IntPtr.Zero), "WlanScan"); }

    public static List<WlanBss> BssList(IntPtr h, Guid g) { return BssList(h, g, false); }

    public static List<WlanBss> BssList(IntPtr h, Guid g, bool withIes) {
        IntPtr list; Check(WlanGetNetworkBssList(h, ref g, IntPtr.Zero, 1, false, IntPtr.Zero, out list), "WlanGetNetworkBssList");
        List<WlanBss> r = new List<WlanBss>();
        try {
            int n = Marshal.ReadInt32(list, 4);
            for (int i = 0; i < n; i++) {                    // WLAN_BSS_ENTRY = 360 bytes
                IntPtr e = IntPtr.Add(list, 8 + i * 360);
                WlanBss b = new WlanBss();
                b.Ssid = Ssid(e); b.Bssid = Mac(IntPtr.Add(e, 40)); b.BssType = Marshal.ReadInt32(e, 48);
                b.Phy = Marshal.ReadInt32(e, 52); b.Rssi = Marshal.ReadInt32(e, 56); b.Quality = Marshal.ReadInt32(e, 60);
                b.FreqKhz = Marshal.ReadInt32(e, 92);
                if (withIes) {                               // ulIeOffset at 352, ulIeSize at 356 (from the entry start)
                    int ieOff = Marshal.ReadInt32(e, 352); int ieLen = Marshal.ReadInt32(e, 356);
                    if (ieOff > 0 && ieLen > 0 && ieLen <= 2048) {
                        byte[] ie = new byte[ieLen]; Marshal.Copy(IntPtr.Add(e, ieOff), ie, 0, ieLen);
                        b.Ies = Convert.ToBase64String(ie);
                    }
                }
                r.Add(b);
            }
        } finally { WlanFreeMemory(list); }
        return r;
    }

    public static List<string> Profiles(IntPtr h, Guid g) {
        IntPtr list; Check(WlanGetProfileList(h, ref g, IntPtr.Zero, out list), "WlanGetProfileList");
        List<string> r = new List<string>();
        try {
            int n = Marshal.ReadInt32(list);
            for (int i = 0; i < n; i++) {                    // WLAN_PROFILE_INFO: WCHAR[256] + flags = 516
                r.Add(Marshal.PtrToStringUni(IntPtr.Add(list, 8 + i * 516)));
            }
        } finally { WlanFreeMemory(list); }
        return r;
    }

    public static void Connect(IntPtr h, Guid g, string profile, string bssid) {
        IntPtr list = IntPtr.Zero;
        try {
            if (!String.IsNullOrEmpty(bssid)) {
                string[] parts = bssid.Split(':', '-');
                if (parts.Length != 6) throw new ArgumentException("bad BSSID: " + bssid);
                list = Marshal.AllocHGlobal(20);             // DOT11_BSSID_LIST with one entry
                for (int i = 0; i < 20; i++) Marshal.WriteByte(list, i, 0);
                Marshal.WriteByte(list, 0, 0x80);            // NDIS_OBJECT_TYPE_DEFAULT
                Marshal.WriteByte(list, 1, 1);               // DOT11_BSSID_LIST_REVISION_1
                Marshal.WriteInt16(list, 2, 20);
                Marshal.WriteInt32(list, 4, 1); Marshal.WriteInt32(list, 8, 1);
                for (int i = 0; i < 6; i++) Marshal.WriteByte(list, 12 + i, Convert.ToByte(parts[i], 16));
            }
            ConnParams p = new ConnParams();
            p.Mode = 0; p.Profile = profile; p.Ssid = IntPtr.Zero; p.Bssids = list; p.BssType = 1; p.Flags = 0;
            Check(WlanConnect(h, ref g, ref p, IntPtr.Zero), "WlanConnect");
        } finally { if (list != IntPtr.Zero) Marshal.FreeHGlobal(list); }
    }
}
}
'@
}

function Select-WlanInterface($h, [string]$want) {
    $all = @([NetDoc.Wlan]::Interfaces($h))
    if ($all.Count -eq 0) { throw 'no wireless interface' }
    if ($want) {
        $wg = [Guid]$want
        $hit = @($all | Where-Object { $_.Guid -eq $wg })
        if ($hit.Count -gt 0) { return $hit[0] }
    }
    $conn = @($all | Where-Object { $_.State -eq 1 })
    if ($conn.Count -gt 0) { return $conn[0] }
    return $all[0]
}
