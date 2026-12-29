// 离线反编译：蓝图类 -> 伪代码 .cpp，其余资产 -> JSON，非资产文件（ini/csv/剧本等）原样导出。
//   dotnet run -c Release -- <Paks目录> <usmap> <输出目录> [路径过滤，默认 Bacchus]
using CUE4Parse.FileProvider;
using CUE4Parse.MappingsProvider.Usmap;
using CUE4Parse.UE4.Assets.Exports;
using CUE4Parse.UE4.Objects.Core.Misc;
using CUE4Parse.UE4.Objects.UObject;
using CUE4Parse.UE4.Versions;
using Newtonsoft.Json;

var (paks, usmap, outDir) = (args[0], args[1], args[2]);
var filter = args.Length > 3 ? args[3] : "Bacchus";

var provider = new DefaultFileProvider(paks, SearchOption.TopDirectoryOnly, new VersionContainer(EGame.GAME_UE5_8), StringComparer.OrdinalIgnoreCase)
{
    MappingsContainer = new FileUsmapTypeMappingsProvider(usmap),
    ReadScriptData = true,
};
provider.Initialize();
provider.SubmitKey(new FGuid(), new CUE4Parse.Encryption.Aes.FAesKey(new byte[32]));
provider.PostMount();
Console.WriteLine($"files: {provider.Files.Count}");
Directory.CreateDirectory(outDir);
File.WriteAllLines(Path.Combine(outDir, "files.txt"), provider.Files.Values.OrderBy(f => f.Path).Select(f => $"{f.Size}\t{f.Path}"));

// 纯美术资产跳过 JSON（体积大、与玩法无关）
var skipTypes = new HashSet<string> { "Texture2D", "StaticMesh", "SkeletalMesh", "AnimSequence", "Material", "MaterialInstanceConstant", "SoundWave", "Skeleton", "PhysicsAsset",
    "NiagaraSystem", "PaperSprite", "PaperFlipbook", "FontFace", "MaterialFunction", "TextureCube", "VolumeTexture", "MapBuildDataRegistry", "ControlRigBlueprintGeneratedClass" };
int bp = 0, js = 0, raw = 0, skip = 0;
var errors = new List<string>();
foreach (var f in provider.Files.Values.Where(f => f.Path.Contains(filter, StringComparison.OrdinalIgnoreCase)).OrderBy(f => f.Path))
{
    var rel = f.Path.Replace('/', Path.DirectorySeparatorChar);
    try
    {
        if (f.Extension is "uasset" or "umap")
        {
            var pkg = provider.LoadPackage(f);
            var exports = pkg.GetExports().ToList();
            var main = exports.FirstOrDefault(e => e.Name.Equals(f.NameWithoutExtension, StringComparison.OrdinalIgnoreCase));
            if (exports.Count == 0 || (main != null && skipTypes.Contains(main.ExportType))) { skip++; continue; }
            var p = Path.Combine(outDir, Path.ChangeExtension(rel, null));
            Directory.CreateDirectory(Path.GetDirectoryName(p)!);
            foreach (var c in exports.OfType<UClass>())
            {
                try { File.WriteAllText($"{p}{(exports.OfType<UClass>().Count() > 1 ? "." + c.Name : "")}.cpp", c.DecompileBlueprintToPseudo()); bp++; }
                catch (Exception e) { errors.Add($"BP {f.Path} {c.Name}: {e.Message}"); }
            }
            File.WriteAllText(p + ".json", JsonConvert.SerializeObject(exports, Formatting.Indented)); js++;
        }
        else if (f.Extension is not ("ubulk" or "uexp" or "uptnl"))
        {
            var p = Path.Combine(outDir, rel);
            Directory.CreateDirectory(Path.GetDirectoryName(p)!);
            File.WriteAllBytes(p, f.Read()); raw++;
        }
    }
    catch (Exception e) { errors.Add($"{f.Path}: {e.GetType().Name} {e.Message}"); }
}
File.WriteAllLines(Path.Combine(outDir, "errors.txt"), errors);
Console.WriteLine($"blueprints {bp}, json {js}, raw {raw}, skipped art {skip}, errors {errors.Count}");
