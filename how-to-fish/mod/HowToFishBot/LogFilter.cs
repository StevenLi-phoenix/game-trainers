using System;
using System.Linq;
using BepInEx.Logging;
using UnityEngine;

namespace HowToFishBot
{
    /// <summary>
    /// Log plumbing only (no game logic touched): drops the endless voice-chat "microphone failed" spam.
    ///  1. wraps Debug.unityLogger.logHandler so managed Debug.Log* calls containing the needle never reach Unity's log
    ///     (so not Player.log, not Application.logMessageReceived, not BepInEx),
    ///  2. wraps every BepInEx log listener so messages that reach BepInEx by other routes (Unity native logs forwarded via
    ///     Application.logMessageReceived) are not written to LogOutput.log / the console.
    /// Native-engine messages (e.g. "Starting microphone failed: ...", logged by Microphone.Start itself) bypass the managed
    /// handler and are still written to Player.log by the engine; they are dropped from the BepInEx outputs only.
    /// </summary>
    public static class LogFilter
    {
        public const string Needle = "microphone";
        public static int Dropped;
        static bool installed;

        static bool Matches(string s)
        {
            return s != null && s.IndexOf(Needle, StringComparison.OrdinalIgnoreCase) >= 0;
        }

        class Handler : ILogHandler
        {
            readonly ILogHandler inner;
            public Handler(ILogHandler inner) { this.inner = inner; }

            public void LogFormat(LogType logType, UnityEngine.Object context, string format, params object[] args)
            {
                string text = format;
                try { if (args != null && args.Length > 0) text = string.Format(format, args); } catch { }
                if (Matches(text)) { Dropped++; return; }
                inner.LogFormat(logType, context, format, args);
            }

            public void LogException(Exception exception, UnityEngine.Object context)
            {
                if (exception != null && Matches(exception.Message)) { Dropped++; return; }
                inner.LogException(exception, context);
            }
        }

        class Listener : ILogListener
        {
            public readonly ILogListener Inner;
            public Listener(ILogListener inner) { Inner = inner; }

            public void LogEvent(object sender, LogEventArgs eventArgs)
            {
                string text = null;
                try { text = eventArgs.Data != null ? eventArgs.Data.ToString() : null; } catch { }
                if (Matches(text)) { Dropped++; return; }
                Inner.LogEvent(sender, eventArgs);
            }

            public void Dispose() { Inner.Dispose(); }
        }

        public static void Install()
        {
            if (installed) return;
            installed = true;
            try
            {
                var cur = Debug.unityLogger.logHandler;
                if (!(cur is Handler)) Debug.unityLogger.logHandler = new Handler(cur);
            }
            catch (Exception e) { Plugin.LogWarn("LogFilter(handler): " + e.Message); }
            try
            {
                var listeners = BepInEx.Logging.Logger.Listeners;
                foreach (var l in listeners.ToArray())
                {
                    if (l is Listener) continue;
                    listeners.Remove(l);
                    listeners.Add(new Listener(l));
                }
            }
            catch (Exception e) { Plugin.LogWarn("LogFilter(listeners): " + e.Message); }
            Plugin.LogInfo("LogFilter installed (voice-chat log spam filter)");
        }
    }
}
