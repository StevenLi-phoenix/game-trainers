using System;
using System.Collections.Generic;
using System.Linq;
using UnityEngine;
using UnityEngine.InputSystem;
using UnityEngine.InputSystem.LowLevel;

namespace HowToFishBot
{
    /// <summary>
    /// Injects keyboard/mouse input as Unity Input System state events on the real Keyboard.current / Mouse.current,
    /// so the game's InputAction callbacks fire exactly as with real devices. All injection is flushed once per frame
    /// (LateUpdate) and applied by the Input System at the start of the next frame.
    /// Never writes game state: the look_at closed loop only produces mouse deltas.
    /// </summary>
    public class Injector
    {
        // ---- held state
        readonly HashSet<Key> held = new HashSet<Key>();
        bool keysDirty;
        ushort buttons;
        bool buttonsDirty;
        Vector2 pendingDelta, pendingScroll;
        Vector2? posOverride;
        bool posDirty;
        readonly Queue<char> pendingText = new Queue<char>();

        class Tap { public Key? K; public int? Btn; public float ReleaseAt; public int ReleaseFrame; public bool Done; public string Name; }
        class Spread { public Vector2 PerFrame; public int Frames; public bool Done; }
        readonly List<Tap> taps = new List<Tap>();
        readonly List<Spread> spreads = new List<Spread>();
        public LookTask Look;
        public AimTask Aim;                                   // in-mod aimbot inner loop (aim_track)
        public Dictionary<string, object> LastAim;            // telemetry of the last finished aim task
        public List<float[]> LastAimTrace = new List<float[]>();
        public List<Dictionary<string, object>> LastAimLog = new List<Dictionary<string, object>>();

        public int InjectedEvents;
        public string LastReleaseReason;

        // ---------------------------------------------------------------- key helpers
        public static bool TryParseKey(string name, out Key k)
        {
            k = Key.None;
            if (string.IsNullOrEmpty(name)) return false;
            string n = name.Trim();
            if (n.Length == 1 && char.IsDigit(n[0])) n = "Digit" + n;
            switch (n.ToLowerInvariant())
            {
                case "esc": n = "Escape"; break;
                case "return": n = "Enter"; break;
                case "ctrl": case "control": n = "LeftCtrl"; break;
                case "shift": n = "LeftShift"; break;
                case "alt": n = "LeftAlt"; break;
                case "caps": n = "CapsLock"; break;
                case "del": n = "Delete"; break;
                case "up": n = "UpArrow"; break;
                case "down": n = "DownArrow"; break;
                case "left": n = "LeftArrow"; break;
                case "right": n = "RightArrow"; break;
            }
            return Enum.TryParse(n, true, out k) && k != Key.None;
        }

        public static int ParseButton(string s)
        {
            switch ((s ?? "left").ToLowerInvariant())
            {
                case "left": case "l": case "lmb": case "0": return 0;
                case "right": case "r": case "rmb": case "1": return 1;
                case "middle": case "m": case "mmb": case "2": return 2;
                case "forward": case "3": return 3;
                case "back": case "4": return 4;
            }
            return -1;
        }

        public bool HasDevices(out string err)
        {
            err = null;
            if (Keyboard.current == null) err = "Keyboard.current is null";
            else if (Mouse.current == null) err = "Mouse.current is null";
            return err == null;
        }

        // ---------------------------------------------------------------- commands (main thread)
        public void KeyDown(Key k) { if (held.Add(k)) keysDirty = true; Plugin.LogDebug("inject key_down " + k); }
        public void KeyUp(Key k) { if (held.Remove(k)) keysDirty = true; Plugin.LogDebug("inject key_up " + k); }

        public object TapKey(Key k, float ms, int frames)
        {
            KeyDown(k);
            var t = new Tap { K = k, Name = k.ToString(), ReleaseAt = Time.realtimeSinceStartup + ms / 1000f, ReleaseFrame = Time.frameCount + Math.Max(2, frames) };
            taps.Add(t);
            return t;
        }

        public void ButtonSet(int b, bool down)
        {
            ushort m = (ushort)(1 << b);
            ushort nb = down ? (ushort)(buttons | m) : (ushort)(buttons & ~m);
            if (nb != buttons) { buttons = nb; buttonsDirty = true; }
            Plugin.LogDebug("inject mouse_button " + b + (down ? " down" : " up"));
        }

        public object TapButton(int b, float ms, int frames)
        {
            ButtonSet(b, true);
            var t = new Tap { Btn = b, Name = "mouse" + b, ReleaseAt = Time.realtimeSinceStartup + ms / 1000f, ReleaseFrame = Time.frameCount + Math.Max(2, frames) };
            taps.Add(t);
            return t;
        }

        public bool TapDone(object tap) { return ((Tap)tap).Done; }

        public void MouseDelta(float dx, float dy, int frames)
        {
            if (frames <= 1) pendingDelta += new Vector2(dx, dy);
            else spreads.Add(new Spread { PerFrame = new Vector2(dx / frames, dy / frames), Frames = frames });
            Plugin.LogDebug("inject mouse_delta " + dx + "," + dy + " frames=" + frames);
        }

        public void MouseMove(float x, float y) { posOverride = new Vector2(x, y); posDirty = true; Plugin.LogDebug("inject mouse_move " + x + "," + y); }
        public void Scroll(float dx, float dy) { pendingScroll += new Vector2(dx, dy); Plugin.LogDebug("inject scroll " + dx + "," + dy); }
        public void Text(string s) { foreach (char c in s) pendingText.Enqueue(c); Plugin.LogDebug("inject text '" + s + "'"); }

        public void ReleaseAll(string why)
        {
            bool any = held.Count > 0 || buttons != 0 || taps.Count > 0 || spreads.Count > 0 || Look != null || pendingDelta != Vector2.zero;
            held.Clear(); keysDirty = true;
            if (buttons != 0) buttonsDirty = true;
            buttons = 0;
            pendingDelta = Vector2.zero; pendingScroll = Vector2.zero;
            foreach (var t in taps) t.Done = true;
            taps.Clear();
            foreach (var s in spreads) s.Done = true;
            spreads.Clear();
            if (Look != null) { Look.Finish("cancelled: " + why); Look = null; }
            if (Aim != null) { var a = Aim; Aim = null; a.Finish("cancelled: " + why, this); EndAim(a); }
            pendingText.Clear();
            LastReleaseReason = why;
            if (any) Plugin.LogDebug("inject release_all (" + why + ")");
            FlushNow();
        }

        public Dictionary<string, object> Describe()
        {
            return new Dictionary<string, object>
            {
                { "held_keys", held.Select(k => k.ToString()).ToList() },
                { "mouse_buttons", Enumerable.Range(0, 5).Where(i => (buttons & (1 << i)) != 0).ToList() },
                { "active_taps", taps.Count },
                { "active_delta_spreads", spreads.Count },
                { "look_active", Look != null }, { "aim_active", Aim != null },
                { "injected_events", InjectedEvents },
                { "mouse_pos_override", posOverride },
            };
        }

        public bool AnythingActive { get { return held.Count > 0 || buttons != 0 || taps.Count > 0 || spreads.Count > 0 || Look != null || Aim != null; } }

        // ---------------------------------------------------------------- per-frame
        public void LateTick()
        {
            // Safety rule: never keep injecting while other players are present.
            if (Safety.OtherPlayersPresent(out _) && (AnythingActive || pendingDelta != Vector2.zero))
                ReleaseAll("other players present");

            float now = Time.realtimeSinceStartup;
            int fr = Time.frameCount;
            for (int i = taps.Count - 1; i >= 0; i--)
            {
                var t = taps[i];
                if (now >= t.ReleaseAt && fr >= t.ReleaseFrame)
                {
                    if (t.K.HasValue) KeyUp(t.K.Value);
                    if (t.Btn.HasValue) ButtonSet(t.Btn.Value, false);
                    t.Done = true;
                    taps.RemoveAt(i);
                }
            }

            for (int i = spreads.Count - 1; i >= 0; i--)
            {
                var s = spreads[i];
                pendingDelta += s.PerFrame;
                if (--s.Frames <= 0) { s.Done = true; spreads.RemoveAt(i); }
            }

            if (Look != null)
            {
                Vector2 d = Look.Step(this);
                pendingDelta += d;
                if (d != Vector2.zero) Plugin.LogDebug("inject mouse_delta (look_at) " + d.x.ToString("0.##") + "," + d.y.ToString("0.##") + " err=" + Look.ErrYaw.ToString("0.###") + "," + Look.ErrPitch.ToString("0.###"));
                if (Look.Finished)
                {
                    Plugin.LogDebug("look_at finished: " + Look.Status + " err=" + Look.ErrYaw.ToString("0.###") + "," + Look.ErrPitch.ToString("0.###"));
                    Look = null;
                }
            }

            if (Aim != null)
            {
                Vector2 d = Aim.Step(this);
                pendingDelta += d;
                if (Aim.Finished) { var a = Aim; Aim = null; EndAim(a); }
            }

            FlushNow();
        }

        void EndAim(AimTask a)
        {
            LastAim = a.Telemetry();
            LastAimTrace = a.TraceBuf;
            LastAimLog = a.Log;
            Plugin.LogDebug("aim_track finished: " + a.LastReason + " frames=" + a.Frames + " shots=" + a.Shots);
        }

        void FlushNow()
        {
            string err;
            if (!HasDevices(out err)) { return; }
            var kb = Keyboard.current;
            var ms = Mouse.current;
            if (keysDirty)
            {
                InputSystem.QueueStateEvent(kb, new KeyboardState(held.ToArray()));
                keysDirty = false;
                InjectedEvents++;
            }
            while (pendingText.Count > 0)
            {
                InputSystem.QueueTextEvent(kb, pendingText.Dequeue());
                InjectedEvents++;
            }
            if (buttonsDirty || posDirty || pendingDelta != Vector2.zero || pendingScroll != Vector2.zero)
            {
                var st = new MouseState
                {
                    position = posOverride ?? ms.position.ReadValue(),
                    delta = pendingDelta,
                    scroll = pendingScroll,
                    buttons = buttons,
                };
                InputSystem.QueueStateEvent(ms, st);
                InjectedEvents++;
                if (pendingDelta != Vector2.zero) LastInjectedDelta = pendingDelta;
                buttonsDirty = false; posDirty = false;
                pendingDelta = Vector2.zero; pendingScroll = Vector2.zero;
            }
        }

        public Vector2 LastInjectedDelta;
    }

    /// <summary>Closed-loop camera aiming that only produces mouse deltas using the game's own sensitivity math.</summary>
    public class LookTask
    {
        public bool UseTarget;
        public Vector3 TargetPos;
        public float TargetYaw, TargetPitch;
        public float Tolerance = 0.1f;
        public float Timeout = 4f;
        public float MaxSpeed; // deg/s, 0 = unlimited
        public float Gain = 0.85f;
        public float StartTime = Time.realtimeSinceStartup;
        public bool Finished;
        public bool Success;
        public string Status = "running";
        public float ErrYaw, ErrPitch;

        int stable, stuck, noEffect;
        float kx, ky;          // signed degrees per mouse pixel (yaw, pitch)
        bool kInit;
        Vector2 lastInj;
        Vector3 lastRot;
        bool haveLast;

        public static float WrapDeg(float a) { a %= 360f; if (a > 180f) a -= 360f; if (a < -180f) a += 360f; return a; }
        public static float NormPitch(float x) { x %= 360f; if (x > 180f) x -= 360f; return x; }

        public void Finish(string status) { Finished = true; Status = status; }

        public Dictionary<string, object> Result()
        {
            return new Dictionary<string, object>
            {
                { "ok", Success },
                { "status", Status },
                { "err_yaw", ErrYaw }, { "err_pitch", ErrPitch },
                { "elapsed", Time.realtimeSinceStartup - StartTime },
            };
        }

        public static bool ReadCamera(out Transform camT, out Vector3 rot, out object player)
        {
            camT = null; rot = Vector3.zero;
            player = R.GetS("Player", "LocalPlayer");
            if (player == null) return false;
            camT = R.Get(player, "Camera.CamTransform") as Transform;
            var rv = R.Get(player, "Camera._rot");
            if (rv is Vector3 v) rot = v;
            return camT != null;
        }

        public Vector2 Step(Injector inj)
        {
            Transform camT; Vector3 rot; object player;
            if (!ReadCamera(out camT, out rot, out player)) { Finish("failed: no local player/camera"); return Vector2.zero; }
            float t = Time.realtimeSinceStartup - StartTime;
            if (t > Timeout) { Finish("timeout"); return Vector2.zero; }

            bool blocked = R.Bool(R.Get(player, "BlockInputs"));
            bool locked = R.Bool(R.Member(R.T("PlayerCamera"), "_mouseLocked"));
            if (blocked || !locked)
            {
                if (++stuck > 45) Finish("failed: look input blocked (blocked=" + blocked + ", mouse_locked=" + locked + ")");
                haveLast = false;
                return Vector2.zero;
            }
            stuck = 0;

            Vector3 e = camT.eulerAngles;
            float yaw = e.y, pitch = NormPitch(e.x);
            float tyaw = TargetYaw, tpitch = TargetPitch;
            if (UseTarget)
            {
                Vector3 dir = TargetPos - camT.position;
                float mag = dir.magnitude;
                if (mag < 1e-4f) { Finish("failed: target at camera position"); return Vector2.zero; }
                tyaw = Mathf.Atan2(dir.x, dir.z) * Mathf.Rad2Deg;
                tpitch = -Mathf.Asin(Mathf.Clamp(dir.y / mag, -1f, 1f)) * Mathf.Rad2Deg;
            }
            tpitch = Mathf.Clamp(tpitch, -89.9f, 89.9f);
            ErrYaw = WrapDeg(tyaw - yaw);
            ErrPitch = tpitch - pitch;

            // ---- model: LookInput = (-raw.y, raw.x) * sensitivity * SensMulti * 0.025 (PlayerCamera.MouseInput)
            float sens = R.Float(R.Member(R.T("PlayerCamera"), "_sensitivity"), 0.5f);
            float sensMulti = R.Float(R.Get(player, "Camera.SensMulti"), 1f);
            bool invX = R.Bool(R.Member(R.T("PlayerCamera"), "_invertX"));
            bool invY = R.Bool(R.Member(R.T("PlayerCamera"), "_invertY"));
            float baseK = sens * sensMulti * 0.025f;
            float mkx = baseK * (invX ? -1f : 1f);     // yaw degrees per +x pixel
            float mky = -baseK * (invY ? -1f : 1f);    // pitch degrees per +y pixel (mouse up => look up => pitch down value)
            if (!kInit) { kx = mkx; ky = mky; kInit = true; }
            else
            {
                // keep model magnitude in sync with FOV/ADS changes unless we have measurements
                kx = Mathf.Sign(kx) * Mathf.Abs(kx);
            }

            // ---- adaptive calibration from last frame's injection (observed on _rot, immune to head-bob/shake)
            if (haveLast && lastInj != Vector2.zero)
            {
                float oy = WrapDeg(rot.y - lastRot.y), op = rot.x - lastRot.x;
                float expY = lastInj.x * mkx, expP = lastInj.y * mky;
                bool applied = Mathf.Abs(oy) > 0.02f * Mathf.Abs(expY) || Mathf.Abs(op) > 0.02f * Mathf.Abs(expP);
                if (!applied && (Mathf.Abs(expY) > 0.05f || Mathf.Abs(expP) > 0.05f))
                {
                    noEffect++;
                    if (noEffect == 1 || noEffect == 2) { lastInj = Vector2.zero; return Vector2.zero; } // input not processed yet: wait, don't double-inject
                    if (noEffect > 6) { Finish("failed: camera not responding to injected mouse input"); return Vector2.zero; }
                }
                else noEffect = 0;
                if (Mathf.Abs(lastInj.x) > 0.5f && Mathf.Abs(expY) > 0.05f)
                {
                    float m = oy / lastInj.x;
                    if (Mathf.Sign(m) == Mathf.Sign(mkx) && Mathf.Abs(m) > 0.1f * Mathf.Abs(mkx) && Mathf.Abs(m) < 10f * Mathf.Abs(mkx)) kx = Mathf.Lerp(kx, m, 0.7f);
                }
                if (Mathf.Abs(lastInj.y) > 0.5f && Mathf.Abs(expP) > 0.05f)
                {
                    float m = op / lastInj.y;
                    if (Mathf.Sign(m) == Mathf.Sign(mky) && Mathf.Abs(m) > 0.1f * Mathf.Abs(mky) && Mathf.Abs(m) < 10f * Mathf.Abs(mky)) ky = Mathf.Lerp(ky, m, 0.7f);
                }
            }

            lastRot = rot; haveLast = true;

            if (Mathf.Abs(ErrYaw) <= Tolerance && Mathf.Abs(ErrPitch) <= Tolerance)
            {
                if (++stable >= 2) { Success = true; Finish("converged"); return Vector2.zero; }
                lastInj = Vector2.zero;
                return Vector2.zero;
            }
            stable = 0;

            float stepYaw = ErrYaw * Gain, stepPitch = ErrPitch * Gain;
            if (MaxSpeed > 0)
            {
                float lim = MaxSpeed * Mathf.Max(Time.unscaledDeltaTime, 0.001f);
                float mag = Mathf.Sqrt(stepYaw * stepYaw + stepPitch * stepPitch);
                if (mag > lim) { stepYaw *= lim / mag; stepPitch *= lim / mag; }
            }
            float dx = Mathf.Abs(kx) > 1e-6f ? stepYaw / kx : 0f;
            float dy = Mathf.Abs(ky) > 1e-6f ? stepPitch / ky : 0f;
            dx = Mathf.Clamp(dx, -6000f, 6000f); dy = Mathf.Clamp(dy, -6000f, 6000f);
            lastInj = new Vector2(dx, dy);
            return lastInj;
        }
    }
}
