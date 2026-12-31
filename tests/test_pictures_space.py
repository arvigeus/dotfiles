"""Pictures uses the real fullscreen host and owned workers without network access."""

import unittest
import support
from test_movies_space import setup as host_setup


def setup(root):
    host_setup(root)
    (root / 'art.svg').write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="800" height="450"><rect width="800" height="450" fill="#78a078"/></svg>'
    )
    (root / 'spaces/pictures/backend.py').write_text(
        """import sys,time
sys.path.insert(0,%r)
from spaces.pictures.backend import run,clean_item,PROVIDERS
from spaces.movies.worker import serve
item=clean_item({'provider':'wallhaven','id':'abc123','path':'https://w.wallhaven.cc/full/ab/wallhaven-abc123.jpg'})
item.update(title='Mountain lake',preview=%r,path=%r,resolution='3840 × 2160')
def handle(r):
 if r['op']=='providers':return {'providers':[PROVIDERS['wallhaven']],'currentProvider':'wallhaven'}
 if r['op']=='browse' and not r.get('favorites'):return {'items':[item],'next':0}
 if r['op']=='favorite':return {'favorite':True}
 if r['op']=='random':time.sleep(.2);return {'wallpaper':dict(item,id='def456')}
 if r['op']=='set':time.sleep(.25);return {'message':'Wallpaper and lock updated'}
 return run(r)
serve(handle,controls=('set','favorite','savePreferences'))
"""
        % (
            str(support.DESKTOP),
            (root / 'art.svg').as_uri(),
            (root / 'art.svg').as_uri(),
        )
    )


def deferred_engine_tags_setup(root):
    setup(root)
    image = (root / 'art.svg').as_uri()
    (root / 'spaces/pictures/backend.py').write_text(
        """import sys
sys.path.insert(0, %r)
from spaces.movies.worker import serve
from spaces.pictures.wallpaper_engine import PROVIDER as descriptor
options={'tag':[{'label':'All tags','value':''},{'label':'Nature','value':'nature'}]}
item={'provider':'wallpaper_engine','providerName':'Wallpaper Engine','id':'123456','title':'Fixture wallpaper','path':%r,'preview':%r,'thumbLarge':%r,'url':'https://steamcommunity.com/sharedfiles/filedetails/?id=123456','installed':True,'type':'scene','tags':['Nature'],'metadata':[],'description':'','width':0,'height':0}
def handle(request):
 op=request['op']
 if op=='preferences':return {'grid':False,'provider':'wallpaper_engine','filters':{'wallpaper_engine':{'source':'workshop','tag':'nature','sorting':'title'}}}
 if op=='savePreferences':return {'success':True}
 if op=='providers':return {'providers':[descriptor],'currentProvider':'wallpaper_engine'}
 if op=='installedTags':return options
 if op=='browse':
  if request.get('favorites'):return {'items':[],'next':0}
  result={'items':[item],'next':0}
  if request.get('filters',{}).get('source')=='installed':result['filterOptions']=options
  return result
 if op=='installationStatus':return {'wallpaper':item,'ready':True,'message':''}
 raise ValueError('Unexpected Pictures operation: '+op)
serve(handle)
"""
        % (str(support.DESKTOP), image, image, image)
    )


@unittest.skipUnless(support.QS, 'Quickshell is required')
class PicturesSpaceTests(unittest.TestCase):
    run_qml = support.run_qml

    def test_wallpaper_engine_tags_load_after_switching_from_workshop_to_installed(
        self,
    ):
        self.run_qml(
            """import QtQuick
import Quickshell
import "ui"
ShellRoot {
 id:root
 property int phase:0
 InteractionState {id:interactions}
 SpaceHost {id:host;interactionState:interactions}
 function check(value,message){if(!value)throw new Error(message);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 Timer {interval:50;running:true;repeat:true;onTriggered:{try{
  if(root.phase===0){SpaceState.open("pictures",Quickshell.screens[0]);root.phase=1;return;}
  const page=host.currentPage;
  if(!page || !page.providerCatalogReady || page.loading || !page.selected.id)return;
  if(root.phase===1){
   check(page.providerId==="wallpaper_engine" && page.filters.source==="workshop","saved Workshop source was not restored");
   page.filtersOpen=true;
   check(page.pendingFilters.tag==="nature","saved tag filter was lost on Workshop source");
   page.updatePendingFilter("source","installed");
   check(page.pendingFilters.tag==="nature","switching to Installed dropped the pending tag");
   root.phase=2;return;
  }
  if(root.phase===2){
   const tagControl=find(host.contentItem,"picturesFilter_tag");
   if(!tagControl || !tagControl.model || tagControl.model.length<2)return;
   check(tagControl.model[1]==="Nature" && tagControl.currentIndex===1,"installed tag combo did not populate and select the saved tag");
   page.applyFilters();root.phase=3;return;
  }
  if(root.phase===3){
   check(page.pendingFilters.tag==="nature" && page.filters.tag==="nature","installed browse changed the saved tag filter");
   page.updatePendingFilter("source","workshop");
   check(page.pendingFilters.tag==="nature","switching back to Workshop dropped the pending tag");
   SpaceState.close("pictures");console.log("DISPLAY_PASS");Qt.quit();
  }
 }catch(error){console.error("DISPLAY_FAIL",error);Qt.quit();}}}
 Timer{interval:12000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout",root.phase,host.currentPage?.error,host.currentPage?.loading,host.currentPage?.providerId,host.currentPage?.providerCatalogReady);Qt.quit();}}
}""",
            setup=deferred_engine_tags_setup,
        )

    def test_empty_registry_can_recover_without_reopening_the_space(self):
        def empty(root):
            setup(root)
            worker = root / 'spaces/pictures/backend.py'
            worker.write_text(
                worker.read_text().replace(
                    'def handle(r):',
                    """first=True
def handle(r):
 global first
 if first and r['op']=='providers':
  first=False
  return dict(providers=[],currentProvider='')""",
                )
            )

        self.run_qml(
            """import QtQuick
import Quickshell
import "ui"
ShellRoot {
 InteractionState{id:interactions}
 SpaceHost{id:host;interactionState:interactions}
 property int step:0
 Timer {interval:80;repeat:true;running:true;onTriggered:{
  if(step===0){SpaceState.open("pictures",Quickshell.screens[0]);step++;return;}
  const page=host.currentPage;
  if(!page||!page.initialized||page.loading)return;
  if(step===1){
   if(!page.error.includes("providers.json")||page.providerCatalogReady)return;
   step++;page.loadProviders(true);return;
  }
  if(page.providerCatalogReady&&page.selected.id==="abc123"&&!page.error){console.log("DISPLAY_PASS");Qt.quit();}
 }}
 Timer {interval:6000;running:true;onTriggered:{console.error("DISPLAY_FAIL",step);Qt.quit();}}
}""",
            setup=empty,
        )

    def test_lifecycle_filters_gallery_favorites_and_apply(self):
        self.run_qml(
            """import QtQuick
import QtQuick.Controls
import Quickshell
import "ui"
ShellRoot {
 id: root
 InteractionState {id:interactions}
 SpaceHost {id:host;interactionState:interactions}
 property var original:null
 property int step:0
 function check(v,m){if(!v)throw new Error(m);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 Timer {interval:50;running:true;repeat:true;onTriggered:{try{
  if(root.step===0){SpaceState.open("pictures",Quickshell.screens[0]);root.step++;return;}
  const page=host.currentPage;
  if(!page || page.loading || !page.selected.id)return;
  if(root.step===1){
   const preview=find(page,"selectedWallpaperImage");
   if(preview.loading || !preview.hasImage || preview.transitioning)return;
   check(page.active,"Pictures not active");root.original=page;
   check(find(host.contentItem,"setWallpaperButton").enabled,"Apply is missing");
   const detail=find(page,"pictureDetails"),content=find(page,"picturesContent"),rail=find(page,"wallpaperRail");
   check(detail.x===16 && detail.width<=1000,"rail detail layout differs from Movies");
   check(Math.abs(rail.y+rail.height-content.height)<2,"rail is not bottom aligned");
   check(find(host.contentItem,"picturesToolbar") && !find(host.contentItem,"picturesSearch").visible,"search is not in the compact toolbar");
   check(find(host.contentItem,"picturesSearchButton").width===42&&find(host.contentItem,"picturesFiltersButton").width===42&&find(host.contentItem,"wallpaperViewButton").width===42,"Pictures toolbar icon sizes differ");
   const filterButton=find(host.contentItem,"picturesFiltersButton"),originalFilters=page.filters;
   check(!filterButton.highlighted,"default Pictures filters appear active");page.filters=Object.assign({},page.filters,{sorting:"toplist"});check(filterButton.highlighted,"active Pictures filter is not indicated");page.filters=originalFilters;
   check(find(host.contentItem,"picturesBackdrop").visible,"selected wallpaper backdrop is missing");
   check(!page.gallery,"gallery loaded before first use");
   find(host.contentItem,"pictureFullImage").clicked();
   check(page.dismissTransient(),"gallery did not take Escape");
   page.gridMode=true;
   check(Math.abs(detail.x-content.width*.55)<2 && Math.abs(detail.width-content.width*.45)<2,"grid detail proportions differ from Movies");
   page.filtersOpen=true;
   check(page.dismissTransient() && !page.filtersOpen,"filters did not dismiss");
   find(host.contentItem,"picturesSearch").text="lake";
   check(page.dismissTransient() && !find(host.contentItem,"picturesSearch").text,"search did not dismiss");
   page.chooseRandom();page.browse(false);
   find(host.contentItem,"favoriteWallpaperButton").clicked();root.step++;return;
  }
  if(root.step===2){if(page.favoriteSaving || page.randomLoading)return;check(page.selected.id==="abc123","late random response replaced a newer catalogue");check(page.isFavorite(page.selected)&&find(page,"favoriteWallpaperButton").highlighted&&find(page,"favoriteWallpaperButton").iconName==="star-filled","favorite did not use the shared selected style");page.setDesktopWallpaper();SpaceState.hide();check(!page.active && SpaceState.runningIds.includes("pictures"),"hide discarded Pictures");root.step++;return;}
  if(root.step===3){if(page.settingWallpaper)return;SpaceState.open("pictures",Quickshell.screens[0]);check(host.currentPage===root.original && page.gridMode,"restore lost retained state");check(page.actionMessage==="Wallpaper and lock updated","background apply was lost");SpaceState.open("movies",Quickshell.screens[0]);root.step++;return;}
  if(root.step===4){if(SpaceState.currentId!=="movies")return;check(SpaceState.runningIds.includes("pictures"),"switch destroyed Pictures");SpaceState.close("pictures");check(SpaceState.runningIds.includes("movies"),"close disturbed Movies");SpaceState.open("pictures",Quickshell.screens[0]);root.step++;return;}
  if(root.step===5){check(page!==root.original,"close did not destroy Pictures");check(page.gridMode,"layout preference did not persist");SpaceState.close("movies");SpaceState.close("pictures");console.log("DISPLAY_PASS");Qt.quit();}
 }catch(e){console.error("DISPLAY_FAIL",e);Qt.quit();}}}
 Timer{interval:11000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout");Qt.quit();}}
}""",
            setup=setup,
        )

    def test_drawer_random_uses_shared_service_without_starting_space(self):
        def action_setup(root):
            setup(root)
            (root / 'spaces/pictures/backend.py').write_text(
                """import sys,time
sys.path.insert(0,%r)
from spaces.movies.worker import serve
def handle(r):
 if r['op']!='randomSet':raise ValueError('Unexpected action')
 time.sleep(.25)
 return {'message':'Wallpaper and lock screen updated'}
serve(handle)
"""
                % str(support.DESKTOP)
            )

        self.run_qml(
            """import QtQuick
import Quickshell
import "ui"
import "spaces/pictures"
ShellRoot {
 id:root
 property int step:0
 Timer {interval:50;running:true;repeat:true;onTriggered:{try{
  if(root.step===0){WallpaperService.randomWallhaven();if(!WallpaperService.busy)throw new Error("action did not start");WallpaperService.randomWallhaven();root.step++;return;}
  if(WallpaperService.busy)return;
  if(WallpaperService.error || !WallpaperService.message)throw new Error("random action failed");
  if(SpaceState.runningIds.includes("pictures"))throw new Error("drawer opened Pictures");
  console.log("DISPLAY_PASS");Qt.quit();
 }catch(e){console.error("DISPLAY_FAIL",e);Qt.quit();}}}
 Timer{interval:8000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout");Qt.quit();}}
}""",
            setup=action_setup,
        )

    def test_private_provider_selection_loads_command_package_and_reports_failure(self):
        def private_setup(root):
            import json

            setup(root)
            config = root / 'config/quickshell/desktop/spaces/pictures'
            package = config / 'providers/personal'
            package.mkdir(parents=True)
            (package / 'provider.py').write_text("""import json,os,sys,time
request=json.load(sys.stdin)
time.sleep(.25)
if os.environ.get('FIXTURE_FAIL'):
 print(json.dumps({'success':False,'error':'Fixture provider is offline.'}))
else:
 print(json.dumps({'success':True,'items':[{'id':'private-video','title':'Private fixture','kind':'video','preview':'','ref':{'id':'private-video'}}],'next':0}))
""")
            for key, name in [
                ('personal', 'Private collection'),
                ('unavailable', 'Unavailable collection'),
            ]:
                target = config / 'providers' / key
                target.mkdir(exist_ok=True)
                (target / 'manifest.json').write_text(
                    json.dumps(
                        dict(
                            api_version=1,
                            id=key,
                            name=name,
                            capabilities=['browse', 'resolve'],
                            command=['python3', str(package / 'provider.py')],
                        )
                    )
                )
            path = config / 'providers.json'
            path.touch(mode=0o600)
            path.write_text(
                json.dumps(
                    dict(
                        providers=[
                            dict(id='personal'),
                            dict(id='unavailable', env={'FIXTURE_FAIL': '1'}),
                        ]
                    )
                )
            )
            worker = root / 'spaces/pictures/backend.py'
            source = worker.read_text().replace(
                'from spaces.movies.worker import serve',
                'from spaces.pictures import providers\nfrom spaces.movies.worker import serve',
            )
            source = source.replace(
                "[PROVIDERS['wallhaven']]",
                "[PROVIDERS['wallhaven']]+[providers.descriptor(p) for p in providers.configured().values()]",
            )
            source = source.replace(
                "if r['op']=='browse' and not r.get('favorites'):",
                "if r['op']=='browse' and not r.get('favorites') and r.get('provider')=='wallhaven':",
            )
            worker.write_text(source)

        self.run_qml(
            """import QtQuick
import Quickshell
import "ui"
ShellRoot {
 id:root
 InteractionState{id:interactions}
 SpaceHost{id:host;interactionState:interactions}
 property int step:0
 function check(v,m){if(!v)throw new Error(m);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 Timer{interval:40;running:true;repeat:true;onTriggered:{try{
  if(root.step===0){SpaceState.open("pictures",Quickshell.screens[0]);root.step++;return;}
  const page=host.currentPage;if(!page)return;
  const choice=find(host.contentItem,"picturesProviderChoice");
  if(root.step===1){
   if(page.loading || !page.selected.id)return;
   check(page.providerOptions.length===3,"private packages not discovered");
   const preview=find(page,"picturePreviewFrame");
   check(preview.width<=preview.height*1.78+1 && preview.height<=360,"preview frame extends beyond the fitted image");
   choice.currentIndex=1;choice.activated(1);
   check(page.providerId==="personal" && page.loading && !page.selected.id && !page.wallpapers.length,"selection kept another provider's artwork");
   check(find(page,"picturesProviderLoading").visible,"provider loading state is missing");root.step++;return;
  }
  if(root.step===2){
   if(page.loading)return;
   check(!page.error && page.selected.provider==="personal" && page.selected.kind==="video","private command results not displayed");
   choice.currentIndex=2;choice.activated(2);check(!page.selected.id,"old private selection survived provider switch");root.step++;return;
  }
  if(root.step===3){if(page.loading)return;check(page.error==="Fixture provider is offline." && !page.selected.id,"provider failure left stale artwork or no error");SpaceState.close("pictures");console.log("DISPLAY_PASS");Qt.quit();}
 }catch(e){console.error("DISPLAY_FAIL",e);Qt.quit();}}}
 Timer{interval:10000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout");Qt.quit();}}
}""",
            setup=private_setup,
        )

    def test_failed_apply_after_moving_on_names_the_failed_wallpaper(self):
        def failing_setup(root):
            setup(root)
            worker = root / 'spaces/pictures/backend.py'
            source = worker.read_text().replace(
                "return {'items':[item],'next':0}",
                "return {'items':[item,dict(item,id='def456',title='Desert road')],'next':0}",
            )
            source = source.replace(
                "if r['op']=='set':time.sleep(.25);return {'message':'Wallpaper and lock updated'}",
                "if r['op']=='set':time.sleep(.4);raise ValueError('Fixture download failed.')",
            )
            worker.write_text(source)

        self.run_qml(
            """import QtQuick
import Quickshell
import "ui"
ShellRoot {
 id:root
 InteractionState{id:interactions}
 SpaceHost{id:host;interactionState:interactions}
 property int step:0
 property int notifications:0
 function check(v,m){if(!v)throw new Error(m);}
 Timer{interval:40;running:true;repeat:true;onTriggered:{try{
  if(root.step===0){SpaceState.open("pictures",Quickshell.screens[0]);root.step++;return;}
  const page=host.currentPage;if(!page||page.loading||page.wallpapers.length<2)return;
  if(root.step===1){
   page.deliverNotification=()=>notifications++;
   page.selectWallpaper(page.wallpapers[0]);page.setDesktopWallpaper();
   page.selectWallpaper(page.wallpapers[1]);
   check(!page.actionFailed && !page.actionMessage,"moving on kept the previous action message");
   root.step++;return;
  }
  if(page.settingWallpaper)return;
  check(page.selected.id==="def456","the failed Apply changed the selection");
  const activity=Array.from(page.data).find(item=>item.objectName==="picturesNotifications");
  check(!page.actionFailed&&!page.actionMessage&&activity.shownJobs.some(job=>job.title==="Mountain lake"&&job.error==="Fixture download failed.")&&notifications===1,"failure was lost or misattributed");
  SpaceState.close("pictures");console.log("DISPLAY_PASS");Qt.quit();
 }catch(e){console.error("DISPLAY_FAIL",e);Qt.quit();}}}
 Timer{interval:9000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout");Qt.quit();}}
}""",
            setup=failing_setup,
        )

    def test_refresh_that_adds_newer_wallpapers_still_pages_at_the_end(self):
        def paging_setup(root):
            setup(root)
            worker = root / 'spaces/pictures/backend.py'
            source = worker.read_text().replace(
                "if r['op']=='browse' and not r.get('favorites'):return {'items':[item],'next':0}",
                """if r['op']=='browse' and not r.get('favorites'):
  calls.append(r.get('page'))
  page=lambda prefix,count:[dict(item,id=f'{prefix}{n:02}',title=f'{prefix} {n}') for n in range(count)]
  if r.get('page')==2:return {'items':page('older',5),'next':0}
  # A refresh returns newer wallpapers ahead of those already shown.
  return {'items':(page('newer',10) if len(calls)>1 else [])+page('shown',30),'next':2 if len(calls)>1 else 0}""",
            )
            worker.write_text(
                source.replace('def handle(r):', 'calls=[]\ndef handle(r):')
            )

        self.run_qml(
            """import QtQuick
import Quickshell
import "ui"
ShellRoot {
 id:root
 InteractionState{id:interactions}
 SpaceHost{id:host;interactionState:interactions}
 property int step:0
 function check(v,m){if(!v)throw new Error(m);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 Timer{interval:60;running:true;repeat:true;onTriggered:{try{
  if(root.step===0){SpaceState.open("pictures",Quickshell.screens[0]);root.step++;return;}
  const page=host.currentPage;if(!page||page.loading||!page.wallpapers.length)return;
  const rail=find(page,"wallpaperRail");
  if(root.step===1){page.selectWallpaper(page.wallpapers[29]);root.step++;return;}
  if(root.step===2){check(rail.atXEnd,"the last wallpaper is not at the rail end");page.browse(false);root.step++;return;}
  if(root.step===3){
   if(page.wallpapers.length<40)return;
   check(rail.originX<0 && rail.atXEnd,"fixture did not shift the rail origin at its end: "+rail.originX);
   root.step++;return;
  }
  if(root.step===4){
   if(page.wallpapers.length<45)return;
   check(page.wallpapers[44].id==="older04","the next page did not follow the refreshed one");
   SpaceState.close("pictures");console.log("DISPLAY_PASS");Qt.quit();
  }
 }catch(e){console.error("DISPLAY_FAIL",e);Qt.quit();}}}
 Timer{interval:9000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout step "+root.step);Qt.quit();}}
}""",
            setup=paging_setup,
        )

    def test_displays_header_has_one_badged_wallpaper_action(self):
        self.run_qml("""import QtQuick
import Quickshell
import "ui"
import "drawers"
ShellRoot {
 id:root
 QtObject {
  id:mock
  property var state:({available:false,displays:[],token:"fixture"})
  property bool loaded:true
  property bool busy:false
  property bool closing:false
  property string error:""
  function observe(owner,active){}
 }
 QtObject {
  id:wallpapers
  property bool busy:false
  property string error:""
  property string message:""
  property int calls:0
  function randomWallhaven(){calls++;}
 }
 FloatingWindow {implicitWidth:480;implicitHeight:200;visible:true
  DisplaysDrawer{id:drawer;visible:false;active:false;service:mock;wallpaperService:wallpapers}
  Loader{id:header;sourceComponent:drawer.headerActions}
 }
 function check(v,m){if(!v)throw new Error(m);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 Timer{interval:250;running:true;onTriggered:{try{
  const button=find(header.item,"displayRandomWallpaper");
  check(button?.contentItem.name==="image-shuffle" && button.contentItem.status===Image.Ready,"random wallpaper icon failed to load");
  let actions=0;for(const child of header.item.children??[])if(typeof child.clicked==="function")actions++;
  check(actions===2&&!find(header.item,"displaySave"),"Displays header has unexpected actions");
  check(find(header.item,"displaySettings").text==="Configure display arrangement","arrangement entry is missing");
  button.clicked();check(wallpapers.calls===1,"badged action does not randomize wallpaper");
  check(!SpaceState.runningIds.includes("pictures"),"wallpaper action opened Pictures");
  wallpapers.busy=true;check(!button.enabled,"busy action remains enabled");
  console.log("DISPLAY_PASS");Qt.quit();
 }catch(e){console.error("DISPLAY_FAIL",e);Qt.quit();}}}
}""")
