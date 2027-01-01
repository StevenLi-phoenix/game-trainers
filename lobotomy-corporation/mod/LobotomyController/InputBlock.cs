using System;
using System.Collections.Generic;
using System.Reflection;
using System.Reflection.Emit;
using HarmonyLib;
using UnityEngine;

namespace LobotomyController
{
    /// <summary>
    /// 游戏没有焦点时，镜头代码读不到键盘、滚轮和鼠标拖动。Unity 直接读设备，禁用窗口挡不住：
    /// 用户在别的窗口滚轮会缩放游戏视角（录像里也看得到）。设了 LC_WIN_POS（窗口摆在屏幕上）时一直屏蔽。
    /// </summary>
    [HarmonyPatch]
    public static class InputBlock
    {
        static readonly bool always = !string.IsNullOrEmpty(Environment.GetEnvironmentVariable("LC_WIN_POS"));
        static bool Blocked { get { return always || !Application.isFocused; } }

        public static float Axis(string name) { return Blocked ? 0f : Input.GetAxis(name); }
        public static bool Key(KeyCode k) { return !Blocked && Input.GetKey(k); }
        public static bool Button(int b) { return !Blocked && Input.GetMouseButton(b); }

        static IEnumerable<MethodBase> TargetMethods()
        {
            yield return AccessTools.Method(typeof(CameraMover), "Update");
            yield return AccessTools.Method(typeof(CameraMover), "LateUpdate");
        }

        static IEnumerable<CodeInstruction> Transpiler(IEnumerable<CodeInstruction> code, MethodBase original)
        {
            var swap = new Dictionary<MethodInfo, MethodInfo>
            {
                { AccessTools.Method(typeof(Input), "GetAxis", new[] { typeof(string) }), AccessTools.Method(typeof(InputBlock), "Axis") },
                { AccessTools.Method(typeof(Input), "GetKey", new[] { typeof(KeyCode) }), AccessTools.Method(typeof(InputBlock), "Key") },
                { AccessTools.Method(typeof(Input), "GetMouseButton", new[] { typeof(int) }), AccessTools.Method(typeof(InputBlock), "Button") },
            };
            int n = 0;
            foreach (var i in code)
            {
                var m = i.operand as MethodInfo;
                MethodInfo to;
                if (m != null && swap.TryGetValue(m, out to)) { i.opcode = OpCodes.Call; i.operand = to; n++; }
                yield return i;
            }
            Plugin.Log("input block: CameraMover." + original.Name + " 替换 " + n + " 处" + (always ? "（常开）" : "（失焦时）"));
        }
    }
}
