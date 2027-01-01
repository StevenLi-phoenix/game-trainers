// 只为离线验证新源码的调用和序列化，实际 Mono/Unity 帧耗时需要正式练习时从 trace 读。
using System;
using System.Collections.Generic;
using System.IO;
using System.Reflection;
using UnityEngine;

namespace UnityEngine
{
    public struct Vector2 { public float x, y; }
    public struct Vector3
    {
        public float x, y, z;
        public Vector3(float x, float y, float z) { this.x = x; this.y = y; this.z = z; }
    }
    public static class Time { public static int frameCount; public static float unscaledDeltaTime = 1f / 60; }
    public static class Screen { public static int width = 1920, height = 1080; }
    public class Transform { public Vector3 position, lossyScale = new Vector3(1, 1, 1); }
    public struct Rect { public float width, height; }
    public class Sprite { public Rect rect = new Rect { width = 400, height = 200 }; public float pixelsPerUnit = 100; }
    public class SpriteRenderer { public Sprite sprite = new Sprite(); }
    public class GameObject { public T GetComponent<T>() where T : new() { return new T(); } }
    public static class Mathf
    {
        public static float Abs(float f) { return Math.Abs(f); }
        public static float Min(float a, float b) { return Math.Min(a, b); }
        public static float Max(float a, float b) { return Math.Max(a, b); }
    }
    public class Camera
    {
        public static Camera main = new Camera();
        public Transform transform = new Transform();
        public float orthographicSize = 10, aspect = 16f / 9;
        public bool slow;
        public Vector3 WorldToScreenPoint(Vector3 p)
        {
            if (slow) { slow = false; System.Threading.Thread.Sleep(2); }
            return new Vector3(960 + 54 * p.x, 540 + 54 * p.y, 20);
        }
    }
}

public enum GameState { PLAYING, PAUSE, STOP }
public class GameManager
{
    public static GameManager currentGameManager = new GameManager();
    public bool ManageStarted = true;
    public float PlayTime = 12.25f;
    public GameState state;
}
public class PlayerModel
{
    public static PlayerModel instance = new PlayerModel();
    public int day = 45;
    public int GetDay() { return day; }
}
public class AgentModel
{
    public bool activated = true;
    public long instanceId;
    public bool IsDead() { return false; }
    public Vector3 GetCurrentViewPosition() { return new Vector3(instanceId, -1, 0); }
}
public class MapNode { public Vector3 GetPosition() { return new Vector3(-3, 4, 0); } }
public class CameraMover
{
    public static CameraMover instance = new CameraMover();
    public class Move { public bool started; }
    public class Limit { public float ortho = 50; }
    public Limit[] Range = { new Limit() };
    public int currentRangeLevel;
    public float CameraOrthographicSize { get { return Camera.main.orthographicSize; } }
    public Move moveScript = new Move();
    public Action endCall;
    public bool IsMovable() { return true; }
    public Vector3 GetMovementClamped(Vector3 p)
    {
        return new Vector3(Math.Min(140, Math.Max(-140, p.x)), Math.Min(10, Math.Max(-150, p.y)), 0);
    }
    public int commands;
    public void CameraMoveEvent(Vector3 p, float ortho, float time) { commands++; }
}
public class EnergyModel
{
    public static EnergyModel instance = new EnergyModel();
    public float GetEnergy() { return 85; }
}
public class StageTypeInfo
{
    public static StageTypeInfo instnace = new StageTypeInfo();
    public float GetEnergyNeed(int day) { return 100; }
}
public class Passage
{
    public bool isActivate = true;
    public Vector3 position;
    public MapNode centerNode = new MapNode();
    public string GetId() { return "hall"; }
}
public class MapGraph
{
    public static MapGraph instance = new MapGraph();
    public Passage[] GetPassageObjectList() { return new Passage[] { new Passage() }; }
}
namespace CreatureCameraUtil
{
    public class CreatureCameraUtil
    {
        public bool IsEnabled = true;
        public class Inspector { public GameObject gameObject = new GameObject(); public Transform transform = new Transform(); }
        public Inspector inspector = new Inspector();
    }
}
public class CreatureBase
{
    public bool isWorkAllocated;
    public CreatureCameraUtil.CreatureCameraUtil nonEscapedUtil = new CreatureCameraUtil.CreatureCameraUtil();
    public CreatureCameraUtil.CreatureCameraUtil escapedUtil = new CreatureCameraUtil.CreatureCameraUtil();
}
public class LookAtMe : CreatureBase { public bool IsInCamera() { return false; } }
public class BloodyTree : CreatureBase { }
public class CreatureModel
{
    public long instanceId;
    public MapNode roomNode = new MapNode();
    public string entryNodeId = "entry";
    public CreatureBase script = new CreatureBase();
    public object currentSkill;
    public bool escaped;
    public bool IsEscaped() { return escaped; }
    public AgentModel GetMovableNode() { return new AgentModel(); }
}
public class AgentManager
{
    public static AgentManager instance = new AgentManager();
    public List<AgentModel> agents = new List<AgentModel>();
    public IList<AgentModel> GetAgentList() { return agents; }
}
public class CreatureManager
{
    public static CreatureManager instance = new CreatureManager();
    public CreatureModel[] rooms = new CreatureModel[45];
    public CreatureModel[] GetCreatureList() { return rooms; }
}

namespace LobotomyController
{
    public static class R
    {
        public static T F<T>(object o, string name) { return (T)o.GetType().GetField(name).GetValue(o); }
    }
    public static class Model
    {
        public static CreatureModel Creature(long id) { return CreatureManager.instance.rooms[id - 1]; }
    }
    public class CmdAttribute : Attribute { public CmdAttribute(string name, string help) { } }
    public class Server
    {
        public static int CurrentClient = 7;
        public bool connected = true;
        public bool Alive(int client) { return connected; }
    }
    public class Plugin
    {
        public static Server Server = new Server();
        public static void Warn(string s) { throw new Exception(s); }
    }
    public static class ShowOffline
    {
        static void Check(bool ok, string detail)
        {
            if (!ok) throw new Exception(detail);
        }

        static void Frame()
        {
            // 仅离线试验把采样间隔跳过去。
            typeof(ViewLog).GetField("next", BindingFlags.NonPublic | BindingFlags.Static).SetValue(null, 0L);
            Time.frameCount++;
            ViewLog.Tick();
        }

        static void Reject(Action f)
        {
            try { f(); } catch (CmdError) { return; }
            throw new Exception("unsafe camera action allowed");
        }

        static string CameraChecks()
        {
            var cm = CameraMover.instance;
            var cam = Camera.main;
            var lam = CreatureManager.instance.rooms[0];
            lam.script = new LookAtMe();
            var layout = new Args(new Dictionary<string, object> { { "layout", true }, { "show", true } });
            var d = (Dictionary<string, object>)ShowCamera.Get(layout);
            Check(((Dictionary<string, object>)d["rooms"]).Count == 45 && ((List<object>)d["zones"]).Count == 1, "camera layout");
            Reject(() => ShowCamera.CheckWork(lam));
            ShowCamera.Check(cm, cam, new Vector3(-30, 0, 0), 7);
            cam.transform.position = new Vector3(-30, 0, 0);
            ShowCamera.CheckWork(lam);
            Reject(() => ShowCamera.Check(cm, cam, new Vector3(30, 0, 0), 7));
            Reject(() => ShowCamera.Check(cm, cam, new Vector3(-300, 0, 0), 7));
            cam.orthographicSize = 5;
            // 中心不在镜头，判定框已经入画。
            cam.transform.position = new Vector3(-10, 0, 0);
            Reject(() => ShowCamera.CheckWork(lam));
            cam.transform.position = new Vector3(-30, 0, 0);
            lam.escaped = true;
            lam.script.escapedUtil.inspector.transform.position = new Vector3(-30, 0, 0);
            Reject(() => ShowCamera.CheckWork(lam));
            lam.escaped = false;
            var tree = CreatureManager.instance.rooms[1];
            tree.script = new BloodyTree { isWorkAllocated = true };
            tree.script.nonEscapedUtil.inspector.transform.position = new Vector3(-30, 0, 0);
            ShowCamera.CheckWork(tree);
            Reject(() => ShowCamera.Check(cm, cam, new Vector3(-65, 0, 0), 5));
            cm.moveScript.started = true;
            Reject(() => ShowCamera.CheckWork(tree));
            cm.moveScript.started = false;
            PlayerModel.instance.day = 49;
            Reject(() => ShowCamera.Check(cm, cam, new Vector3(-30, 0, 0), 5));
            var move = typeof(CameraCommands).GetMethod("Move", BindingFlags.NonPublic | BindingFlags.Static);
            var get = typeof(CameraCommands).GetMethod("Get", BindingFlags.NonPublic | BindingFlags.Static);
            var args = new Args(new Dictionary<string, object> { { "show", true }, { "x", -31 }, { "y", 0 }, { "ortho", 6 } });
            var reads = new List<double>();
            var moves = new List<double>();
            for (int i = 0; i <= 100; i++)
            {
                PlayerModel.instance.day = 47 + i % 2;
                var read = (Dictionary<string, object>)get.Invoke(null, new object[] { args });
                var result = (Dictionary<string, object>)move.Invoke(null, new object[] { args });
                if (i == 0) continue;
                reads.Add((double)read["ms"]);
                moves.Add((double)result["ms"]);
            }
            Check(cm.commands == 101 && GameManager.currentGameManager.state == GameState.PLAYING, "camera controls time");
            reads.Sort();
            moves.Sort();
            return "camera ms p50/p95 " + Json.Serialize(new double[] { reads[49], reads[94], moves[49], moves[94] });
        }

        public static string Run(string scratch)
        {
            var path = Directory.CreateDirectory(Path.Combine(scratch, "logs/play")).FullName;
            int run = (int)(DateTime.UtcNow.Ticks % 1000000000) + 1;
            string file = Path.Combine(path, "run" + run + "-day46.view.jsonl");
            Check(!File.Exists(file), "test filename collision");
            for (int i = 0; i < 45; i++)
            {
                AgentManager.instance.agents.Add(new AgentModel { instanceId = i + 1 });
                CreatureManager.instance.rooms[i] = new CreatureModel { instanceId = i + 1 };
            }
            var a = new Args(new Dictionary<string, object> { { "show", true }, { "path", file + ".txt" }, { "run", run }, { "attempt", 2 } });
            try { ViewLog.Start(a); throw new Exception("wrong path accepted"); } catch (CmdError) { }
            a.Raw["path"] = file;
            ViewLog.Tick();
            Check(!File.Exists(file), "opened without start");
            ViewLog.Start(a);
            Frame();
            ViewLog.Tick();
            Check(ViewLog.Move("agent/7") == 1, "target change");
            CameraMover.instance.moveScript.started = true;
            Camera.main.transform.position = new Vector3(40, 0, 0);
            Frame();
            Camera.main.transform.position = new Vector3(80, 0, 0);
            CameraMover.instance.moveScript.started = false;
            Frame();
            Check(ViewLog.Move("agent/7") == 1, "pan with same target");
            Camera.main.transform.position = new Vector3(120, 0, 0);
            Frame();
            Camera.main.transform.position = new Vector3(0, 0, 0);
            Frame();
            Check(ViewLog.Move("room/7") == 3, "room id is not agent id");
            for (int i = 0; i < 96; i++) Frame();
            Camera.main.slow = true;
            Frame();
            Frame();
            var result = (Dictionary<string, object>)ViewLog.Stop(a);
            var rows = File.ReadAllLines(file);
            Check(rows.Length == 103 && (int)result["samples"] == rows.Length, "duplicate frame or wrong sample count");
            var first = new Args((Dictionary<string, object>)Json.Parse(rows[0]));
            var expected = new int[] { 0, 1, 1, 1, 2, 3 };
            for (int i = 0; i < expected.Length; i++)
                Check(new Args((Dictionary<string, object>)Json.Parse(rows[i])).Int("shot") == expected[i], "shot " + i);
            Check(first.Str("k") == "view" && first.Int("a") == 2 && first.Int("frame") == 1 &&
                  first.Float("t") == 12.25f && first.Long("w") > 1600000000, "header");
            var cam = new Args((Dictionary<string, object>)first.Get("camera"));
            Check(cam.Int("width") == 1920 && cam.Int("height") == 1080 && cam.Float("ortho") == 10, "camera");
            var points = first.List("points");
            var agent = new Args((Dictionary<string, object>)points[0]);
            var room = new Args((Dictionary<string, object>)points[45]);
            Check(points.Count == 90 && agent.Str("kind") == "agent" && agent.Long("id") == 1 &&
                  agent.Float("sx") == 1014 && agent.Float("sy") == 486 && agent.Bool("visible"), "agent");
            Check(!new Args((Dictionary<string, object>)points[44]).Bool("visible"), "offscreen");
            Check(room.Str("kind") == "room" && room.Long("id") == 1 && room.Float("sy") == 756, "room");
            var last = new Args((Dictionary<string, object>)Json.Parse(rows[102]));
            Check(last.Int("prevFrame") == 102 && last.Float("prevMs") > 1 &&
                  last.List("points").Count < 90, "time budget");
            ViewLog.Start(a);
            Frame();
            Plugin.Server.connected = false;
            Frame();
            Check(File.ReadAllLines(file).Length == 104 && !File.Exists(file + ".txt"), "append / disconnect");
            return file + " " + Json.Serialize(result) + " " + CameraChecks();
        }
    }
}
