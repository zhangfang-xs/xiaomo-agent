# 小茉（xiaomo-agent）声卡切换。微信 4.x 通话只用系统默认声卡，语音条按住录音也要把微信的进程声卡切过去。
#   -Mode list    列出所有在用的播放／录音设备（只读）
#   -Mode call    记下现在的默认设备，再把系统默认（和微信进程的默认）切到 Voicemeeter
#   -Mode normal  切回去：优先用 -NormalRender/-NormalCapture 指定的名字，没指定就恢复切之前记下的那两个
# 设备按「名字里包含」匹配（不同电脑的内部编号不一样，不写死）。只改默认设备，不装驱动、不改别的系统设置。
param(
  [ValidateSet('call', 'normal', 'list')][string]$Mode = 'list',
  [string]$CallRender = 'Voicemeeter Input',      # 通话时微信的声音放到这里（Voicemeeter 把它送给助理听）
  [string]$CallCapture = 'Voicemeeter Out B2',    # 通话时微信从这里收音（助理说的话）
  [string]$NormalRender = '',
  [string]$NormalCapture = '',
  [string]$StateFile = '',                         # 记切之前的默认设备
  [string]$Process = 'Weixin',                     # 也给这个进程单独设默认设备（语音条要）
  [switch]$SystemOnly,
  [switch]$AppOnly
)
$ErrorActionPreference = 'Stop'

$cs = @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;

public static class XmAudio {
  [ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")] class MMDeviceEnumeratorCom { }
  [Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
  interface IMMDeviceEnumerator {
    int EnumAudioEndpoints(int dataFlow, int dwStateMask, out IMMDeviceCollection devices);
    int GetDefaultAudioEndpoint(int dataFlow, int role, out IMMDevice ppEndpoint);
    int GetDevice([MarshalAs(UnmanagedType.LPWStr)] string pwstrId, out IMMDevice ppDevice);
    int RegisterEndpointNotificationCallback(IntPtr pClient);
    int UnregisterEndpointNotificationCallback(IntPtr pClient);
  }
  [Guid("0BD7A1BE-7A1A-44DB-8397-CC5392387B5E"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
  interface IMMDeviceCollection {
    int GetCount(out uint pcDevices);
    int Item(uint nDevice, out IMMDevice ppDevice);
  }
  [Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
  interface IMMDevice {
    int Activate(ref Guid iid, int dwClsCtx, IntPtr pActivationParams, out IntPtr ppInterface);
    int OpenPropertyStore(int stgmAccess, out IPropertyStore pps);
    int GetId([MarshalAs(UnmanagedType.LPWStr)] out string ppstrId);
    int GetState(out int pdwState);
  }
  [Guid("886d8eeb-8cf2-4446-8d02-cdba1dbdcf99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
  interface IPropertyStore {
    int GetCount(out uint cProps);
    int GetAt(uint iProp, out PROPERTYKEY pkey);
    int GetValue(ref PROPERTYKEY key, out PROPVARIANT pv);
    int SetValue(ref PROPERTYKEY key, ref PROPVARIANT pv);
    int Commit();
  }
  [StructLayout(LayoutKind.Sequential)] struct PROPERTYKEY { public Guid fmtid; public uint pid; }
  [StructLayout(LayoutKind.Sequential)] struct PROPVARIANT { public short vt, r1, r2, r3; public IntPtr data1; public IntPtr data2; }

  [ComImport, Guid("870AF99C-171D-4F9E-AF0D-E63DF40C2BC9")] class PolicyConfigClient { }
  [Guid("F8679F50-850A-41CF-9C72-430F290290C8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
  interface IPolicyConfig {
    [PreserveSig] int GetMixFormat(string a, IntPtr b);
    [PreserveSig] int GetDeviceFormat(string a, bool b, IntPtr c);
    [PreserveSig] int ResetDeviceFormat(string a);
    [PreserveSig] int SetDeviceFormat(string a, IntPtr b, IntPtr c);
    [PreserveSig] int GetProcessingPeriod(string a, bool b, IntPtr c, IntPtr d);
    [PreserveSig] int SetProcessingPeriod(string a, IntPtr b);
    [PreserveSig] int GetShareMode(string a, IntPtr b);
    [PreserveSig] int SetShareMode(string a, IntPtr b);
    [PreserveSig] int GetPropertyValue(string a, bool b, IntPtr c, IntPtr d);
    [PreserveSig] int SetPropertyValue(string a, bool b, IntPtr c, IntPtr d);
    [PreserveSig] int SetDefaultEndpoint([MarshalAs(UnmanagedType.LPWStr)] string id, int role);
    [PreserveSig] int SetEndpointVisibility(string a, bool b);
  }

  static string NameOf(IMMDevice dev) {
    IPropertyStore ps; dev.OpenPropertyStore(0, out ps);
    var key = new PROPERTYKEY(); key.fmtid = new Guid("A45C254E-DF1C-4EFD-8020-67D146A850E0"); key.pid = 2;
    PROPVARIANT pv; ps.GetValue(ref key, out pv);
    return Marshal.PtrToStringUni(pv.data1) ?? "";
  }

  // flow 0＝播放，1＝录音。返回 "名字|ID" 列表（只列在用的）
  public static List<string> List(int flow) {
    var en = (IMMDeviceEnumerator)(new MMDeviceEnumeratorCom());
    IMMDeviceCollection col; en.EnumAudioEndpoints(flow, 1, out col);
    uint n; col.GetCount(out n);
    var res = new List<string>();
    for (uint i = 0; i < n; i++) {
      IMMDevice d; col.Item(i, out d);
      string id; d.GetId(out id);
      res.Add(NameOf(d) + "|" + id);
    }
    return res;
  }

  public static string Default(int flow) {
    var en = (IMMDeviceEnumerator)(new MMDeviceEnumeratorCom());
    IMMDevice d;
    if (en.GetDefaultAudioEndpoint(flow, 1, out d) != 0 || d == null) return "";
    string id; d.GetId(out id);
    return NameOf(d) + "|" + id;
  }

  public static int SetDefault(string id) {
    var cfg = (IPolicyConfig)(new PolicyConfigClient());
    int hr = 0;
    for (int role = 0; role < 3; role++) { int r = cfg.SetDefaultEndpoint(id, role); if (r != 0) hr = r; }
    return hr;
  }

  // ---- 给某个进程单独设默认设备（Windows 10/11「应用音量和设备首选项」同一个接口）----
  [DllImport("combase.dll")] static extern int RoInitialize(int t);
  [DllImport("combase.dll")] static extern int WindowsCreateString([MarshalAs(UnmanagedType.LPWStr)] string s, int n, out IntPtr h);
  [DllImport("combase.dll")] static extern int WindowsDeleteString(IntPtr h);
  [DllImport("combase.dll")] static extern int RoGetActivationFactory(IntPtr cls, ref Guid iid, out IntPtr f);
  [ComImport, Guid("2A59116D-6C4F-45E0-A74F-707E3FEF9258"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
  interface IAudioPolicyConfigFactory {
    void GetIids(out uint c, out IntPtr i); void GetRuntimeClassName(out IntPtr n); void GetTrustLevel(out int t);
    int GetPersistedDefaultAudioEndpoint(uint pid, int flow, int role, out IntPtr id);
    int SetPersistedDefaultAudioEndpoint(uint pid, int flow, int role, IntPtr id);
    int ClearAllPersistedApplicationDefaultEndpoints();
  }
  [ComImport, Guid("AB3D4648-E242-459F-B02F-541C70306324"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
  interface IAudioPolicyConfigFactory11 {
    void GetIids(out uint c, out IntPtr i); void GetRuntimeClassName(out IntPtr n); void GetTrustLevel(out int t);
    int GetPersistedDefaultAudioEndpoint(uint pid, int flow, int role, out IntPtr id);
    int SetPersistedDefaultAudioEndpoint(uint pid, int flow, int role, IntPtr id);
    int ClearAllPersistedApplicationDefaultEndpoints();
  }
  public static string SetForProcess(uint pid, int flow, string deviceId) {
    RoInitialize(1);
    IntPtr cls; WindowsCreateString("Windows.Media.Internal.AudioPolicyConfig", 40, out cls);
    try {
      Guid g1 = new Guid("2A59116D-6C4F-45E0-A74F-707E3FEF9258"), g2 = new Guid("AB3D4648-E242-459F-B02F-541C70306324");
      IntPtr f; bool win11 = false;
      if (RoGetActivationFactory(cls, ref g1, out f) != 0 || f == IntPtr.Zero) {
        if (RoGetActivationFactory(cls, ref g2, out f) != 0 || f == IntPtr.Zero) return "FACTORY_FAIL";
        win11 = true;
      }
      IntPtr dev = IntPtr.Zero;
      if (!string.IsNullOrEmpty(deviceId)) WindowsCreateString(deviceId, deviceId.Length, out dev);
      try {
        int hr = 0;
        for (int role = 0; role < 3; role++) {
          int r = win11 ? ((IAudioPolicyConfigFactory11)Marshal.GetObjectForIUnknown(f)).SetPersistedDefaultAudioEndpoint(pid, flow, role, dev)
                        : ((IAudioPolicyConfigFactory)Marshal.GetObjectForIUnknown(f)).SetPersistedDefaultAudioEndpoint(pid, flow, role, dev);
          if (r != 0) hr = r;
        }
        return "hr=" + hr;
      } finally { if (dev != IntPtr.Zero) WindowsDeleteString(dev); }
    } finally { WindowsDeleteString(cls); }
  }
}
'@
Add-Type -TypeDefinition $cs -Language CSharp

function Find-Device([int]$flow, [string]$name) {
  $rows = @([XmAudio]::List($flow) | ForEach-Object { , ($_.Split('|', 2)) })
  foreach ($parts in $rows) { if ($parts[0] -eq $name) { return $parts } }          # 名字一模一样的优先
  foreach ($parts in $rows) { if ($parts[0] -like ('*' + $name + '*')) { return $parts } }
  return $null
}

if ($Mode -eq 'list') {
  Write-Output ('DEFAULT_RENDER=' + [XmAudio]::Default(0))
  Write-Output ('DEFAULT_CAPTURE=' + [XmAudio]::Default(1))
  foreach ($r in [XmAudio]::List(0)) { Write-Output ('RENDER=' + $r) }
  foreach ($r in [XmAudio]::List(1)) { Write-Output ('CAPTURE=' + $r) }
  exit 0
}

if ($Mode -eq 'call') {
  $render = Find-Device 0 $CallRender
  $capture = Find-Device 1 $CallCapture
  if (-not $render -or -not $capture) {
    Write-Output ('NO_DEVICE render=' + [bool]$render + ' capture=' + [bool]$capture + '（装好 Voicemeeter 了吗？用 -Mode list 看设备名）')
    exit 3
  }
  if ($StateFile) {                                # 记下切之前的，切回时照原样恢复
    $before = @{ render = [XmAudio]::Default(0); capture = [XmAudio]::Default(1) }
    if ($before.render -notlike ('*' + $CallRender + '*')) {
      New-Item -ItemType Directory -Force -Path (Split-Path $StateFile) | Out-Null
      ($before | ConvertTo-Json) | Set-Content -LiteralPath $StateFile -Encoding UTF8
    }
  }
} else {
  $render = $null; $capture = $null
  if ($NormalRender) { $render = Find-Device 0 $NormalRender }
  if ($NormalCapture) { $capture = Find-Device 1 $NormalCapture }
  if ((-not $render -or -not $capture) -and $StateFile -and (Test-Path -LiteralPath $StateFile)) {
    $saved = Get-Content -LiteralPath $StateFile -Raw -Encoding UTF8 | ConvertFrom-Json
    if (-not $render -and $saved.render) { $render = $saved.render.Split('|', 2) }
    if (-not $capture -and $saved.capture) { $capture = $saved.capture.Split('|', 2) }
  }
  if (-not $render -or -not $capture) {
    Write-Output 'NO_NORMAL_DEVICE（config.toml 里写上 audio.normal_render / normal_capture）'
    exit 3
  }
}

if (-not $AppOnly) {
  $hr1 = [XmAudio]::SetDefault($render[1]); $hr2 = [XmAudio]::SetDefault($capture[1])
  Write-Output ('SYSTEM render=' + $render[0] + ' hr=' + $hr1 + ' capture=' + $capture[0] + ' hr=' + $hr2)
}
if (-not $SystemOnly -and $Process) {
  foreach ($p in @(Get-Process -Name $Process -ErrorAction SilentlyContinue)) {
    $a = if ($Mode -eq 'call') { $render[1] } else { '' }       # 切回时清掉进程单独设定，跟系统默认走
    $b = if ($Mode -eq 'call') { $capture[1] } else { '' }
    Write-Output ('APP ' + $p.Id + ' render ' + [XmAudio]::SetForProcess([uint32]$p.Id, 0, $a) + ' capture ' + [XmAudio]::SetForProcess([uint32]$p.Id, 1, $b))
  }
}
Write-Output ('NOW_RENDER=' + [XmAudio]::Default(0))
Write-Output ('NOW_CAPTURE=' + [XmAudio]::Default(1))
