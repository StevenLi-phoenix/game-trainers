// 在游戏外加载全部内容，按游戏数据库的排版取出每一条的数值，连同科技树输出成 JSON
importPackage(Packages.arc, Packages.arc.util, Packages.arc.struct, Packages.arc.files, Packages.arc.mock, Packages.arc.graphics, Packages.arc.graphics.g2d, Packages.arc.scene, Packages.arc.scene.ui, Packages.arc.scene.ui.layout, Packages.arc.scene.style, Packages.mindustry, Packages.mindustry.core, Packages.mindustry.content, Packages.mindustry.ui, Packages.mindustry.gen, Packages.mindustry.world, Packages.mindustry.type);
var log=[]; function step(n,f){ try{ f(); log.push('ok '+n) }catch(e){ var j=e.javaException||e.rhinoException; log.push('!! '+n+': '+e+' @'+(e.lineNumber||'')); if(j&&j.getCause&&j.getCause()) log.push('   cause '+j.getCause()) ; if(e.javaException){ var st=e.javaException.getStackTrace(); for(var i=0;i<Math.min(5,st.length);i++) log.push('      '+st[i]) } } }
var J=java.lang;
step('core',()=>{ Core.app=new MockApplication(); Core.files=new MockFiles(); Core.graphics=new MockGraphics(); Core.input=new MockInput(); Core.audio=new MockAudio(); Core.gl=Core.gl20=new MockGL20(); });
step('settings',()=>{ Core.settings=new MockSettings(); });
step('bundle',()=>{ var fi=new Fi('bundles/bundle',Files.FileType.classpath); Core.bundle=I18NBundle.createBundle(fi,new java.util.Locale('zh','CN')); });
step('atlas',()=>{ Core.atlas=TextureAtlas.blankAtlas(); });
step('vars',()=>{ Vars.headless=true; });
step('content',()=>{ Vars.content=new ContentLoader(); Vars.content.createBaseContent(); });
step('init',()=>{ Vars.content.init(); });
var F=(n)=>java.lang.Class.forName(n,true,java.lang.ClassLoader.getSystemClassLoader());
var reg=new TextureRegion(); reg.width=reg.height=32;
step('texture',()=>{ var u=F('sun.misc.Unsafe').getDeclaredField('theUnsafe'); u.setAccessible(true); var t=u.get(null).allocateInstance(F('arc.graphics.Texture')); t.width=t.height=64; reg.texture=t; });
step('state',()=>{ Vars.state=new GameState(); });
step('indexer',()=>{ Vars.indexer=new Packages.mindustry.ai.BlockIndexer(); });
step('font',()=>{ var fd=new Font.FontData(); fd.missingGlyph=new Font.Glyph(); var regs=new Seq(); regs.add(reg);
  F('mindustry.ui.Fonts').getFields().forEach(f=>{ if(f.getType().getSimpleName()=='Font') f.set(null,new Font(fd,regs,true)) }); });
step('fill',()=>{ var made=[]; ['mindustry.gen.Tex','mindustry.gen.Icon'].forEach(n=>F(n).getFields().forEach(f=>{ var t=f.getType().getSimpleName(); if(t=='NinePatchDrawable') f.set(null,new NinePatchDrawable()); else if(t=='Drawable'||t=='TextureRegionDrawable') f.set(null,new TextureRegionDrawable(reg)); else made.push(n+'.'+f.getName()+':'+t) })); });
step('white',()=>{ ['white','whiteui','error','clear'].forEach(n=>{ if(!Core.atlas.has(n)) Core.atlas.addRegion(n,reg) }) });
step('scene',()=>{ Core.scene=new Scene(); });
step('styles',()=>{ for(var n=0;n<80;n++){ try{ Styles.load(); break }catch(e){ var m=/(?:region|drawable) ["'](.*?)["']/i.exec(String(e)); if(!m) throw e; var ar=Core.atlas.addRegion(m[1],reg); ar.splits=java.lang.reflect.Array.newInstance(java.lang.Integer.TYPE,4); ar.pads=ar.splits } } });
step('defaults',()=>{ var ls=new Label.LabelStyle(Fonts.def,Color.white); Core.scene.addStyle(F('arc.scene.ui.Label$LabelStyle'),ls); var n=[]; F('mindustry.ui.Styles').getFields().forEach(f=>{ var v=f.get(null); if(String(f.getName()).indexOf('default')==0&&v!=null){ Core.scene.addStyle(f.getType(),v); n.push(f.getName()) } }); });
step('icons',()=>{ Vars.content.getContentMap().forEach(seq=>{ for(var i=0;i<seq.size;i++){ var x=seq.get(i); ['uiIcon','fullIcon','region','shadowRegion'].forEach(k=>{ try{ if(k in x) x[k]=reg }catch(e){} }); if(x instanceof UnitType){ for(var w=0;w<x.weapons.size;w++) x.weapons.get(w).region=reg } } }) });
function texts(el,out){ if(el instanceof Label){ var t=String(el.getText()); if(t.trim()) out.push(t) } else if(el instanceof Group){ var ch=el.getChildren(); for(var i=0;i<ch.size;i++) texts(ch.get(i),out) } return out }
function stats(c){ var o=[]; c.checkStats(); var m=c.stats.toMap(); var cats=m.keys().toSeq(); for(var i=0;i<cats.size;i++){ var mm=m.get(cats.get(i)); var ks=mm.keys().toSeq(); for(var k=0;k<ks.size;k++){ var st=ks.get(k), t=new Table(), vs=mm.get(st); for(var q=0;q<vs.size;q++){ try{ vs.get(q).display(t) }catch(e){ o.push('ERR '+st.name+' '+String(e).slice(0,160)) } } o.push([String(st.name), st.localized()+'', texts(t,[]).join(' ')]) } } return o }
var S=(x)=>x==null?null:String(x);
var out={version:S(Packages.mindustry.core.Version.buildString?Packages.mindustry.core.Version.buildString():''),content:{},tree:[]};
step('all',()=>{ Vars.content.getContentMap().forEach(seq=>{ for(var i=0;i<seq.size;i++){ var c=seq.get(i); if(!(c instanceof Packages.mindustry.ctype.UnlockableContent)) continue;
  var e={type:S(c.getContentType()),zh:S(c.localizedName),desc:S(c.description),details:S(c.details),always:!!c.alwaysUnlocked,hidden:!!c.isHidden(),stats:[]};
  if(c instanceof Block){ e.category=S(c.category); e.cost=Array.from(c.requirements).map(s=>[S(s.item.name),Number(s.amount)]) }
  try{ e.stats=stats(c) }catch(x){ e.stats=['ERR '+x] } out.content[S(c.name)]=e } }) });
step('tree',()=>{ for(var i=0;i<TechTree.all.size;i++){ var n=TechTree.all.get(i), o=[]; for(var k=0;k<n.objectives.size;k++){ var q=n.objectives.get(k); o.push([S(q.getClass().getSimpleName()), S(q.display()), q.content?S(q.content.name):null]) }
  out.tree.push({name:S(n.content.name),parent:n.parent?S(n.parent.content.name):null,planet:n.rootNode||n.planet?S((n.planet||(n.rootNode&&n.rootNode.planet)||'')):null,cost:Array.from(n.requirements).map(s=>[S(s.item.name),Number(s.amount)]),need:o}) } });
out.log=log; JSON.stringify(out)
