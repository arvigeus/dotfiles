"""Movies runs through the real SpaceHost with isolated media workers."""

import unittest
import support


def setup(root):
    support.floating_window(root / 'ui/InteractionWindow.qml', 1440, 900)
    # Real catalogue, aliases and worker transport; seeded cache avoids APIs.
    import sys

    sys.path.insert(0, str(support.DESKTOP))
    from spaces.movies.backend import Backend

    backend = Backend(
        root / 'config/quickshell/desktop/spaces/movies/media.json',
        root / 'data/quickshell/desktop/spaces/movies',
        root / 'cache',
    )
    movie = dict(
        id='tt001',
        imdbId='tt001',
        kind='movie',
        title='Fixture movie',
        year='2024',
        overview='A saved movie',
        poster='',
        backdrop='',
    )
    backend.put(backend.browse_key('movie', '', {}, ''), dict(items=[movie], next=''))
    backend.save_title(movie)
    backend.put('detail:tt001', movie)
    backend.put('art:tt001', dict(title=movie, warnings=[], version=3))
    # Providers and qBittorrent are not contacted by the fixture.
    (root / 'spaces/movies/torrent_backend.py').write_text(
        "import json,sys\nfor line in sys.stdin:\n r=json.loads(line);print(json.dumps(dict(id=r['id'],result=[])),flush=True)\n"
    )


@unittest.skipUnless(support.QS, 'Quickshell is required')
class MoviesSpaceTests(unittest.TestCase):
    run_qml = support.run_qml

    def test_staff_profile_pagination_across_formats(self):
        def seeded(root):
            setup(root)
            from spaces.movies.backend import Backend

            db = Backend(
                root / 'config/quickshell/desktop/spaces/movies/media.json',
                root / 'data/quickshell/desktop/spaces/movies',
                root / 'cache',
            )
            for page, kind in enumerate(('movie', 'tv'), 1):
                credit = dict(
                    id=f'mal:{page}',
                    malId=page,
                    kind=kind,
                    title=kind,
                    roles=['Voice'],
                    characters=['Hero'],
                )
                db.put(
                    f'staff:42:{page}',
                    dict(
                        name='Fixture',
                        url='https://anilist.co/staff/42',
                        credits=[credit],
                        nextPage=2 if page == 1 else 0,
                    ),
                )

        self.run_qml(
            """import QtQuick
import Quickshell
import "ui"
ShellRoot {
 id:root
 InteractionState {id:interactions}
 SpaceHost {id:host;interactionState:interactions}
 property int step:0
 Timer {interval:60;running:true;repeat:true;onTriggered:{try{
  if(!root.step){SpaceState.open("movies",Quickshell.screens[0]);root.step++;return;}
  const page=host.currentPage;if(!page||page.loading||page.titleLoading||page.extraLoading)return;
  if(root.step===1){page.showPerson({name:"Fixture",url:"https://anilist.co/staff/42"});root.step++;return;}
  if(page.tab!=="person"||page.personCredits.length!==root.step-1)throw new Error("profile "+page.detailError);
  if(root.step===2){page.showPerson(page.personDetails,page.personDetails.nextPage);root.step++;return;}
  SpaceState.close("movies");console.log("DISPLAY_PASS");Qt.quit();
 }catch(error){console.error("DISPLAY_FAIL",error);Qt.quit();}}}
 Timer {interval:12000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout",root.step);Qt.quit();}}
}""",
            setup=seeded,
        )

    def test_local_posters_follow_visible_rail_and_grid_without_rescanning(self):
        def local_setup(root):
            setup(root)
            (root / 'spaces/movies/backend.py').write_text("""import json,sys
reads=0
for line in sys.stdin:
 r=json.loads(line); op=r['op']
 if op=='init':result=dict(providers=[],episodeProviders=[],animeProviders=[],genres=[])
 elif op=='local_titles':
  reads+=1
  result=dict(items=[dict(id=str(i),kind='movie',title='Film '+str(i),reads=reads) for i in range(200)])
 elif op=='local_posters':
  assert 0<len(r['titles'])<=8
  result=[dict(id=t['id'],poster='file:///missing-poster-'+t['id']) for t in r['titles']]
 elif op=='details':result=r['title']
 elif op=='artwork':result=dict(title=r['title'],warnings=[])
 elif op=='local_files':result=[]
 else:result={}
 print(json.dumps(dict(id=r['id'],result=result)),flush=True)
""")

        self.run_qml(
            """import QtQuick
import Quickshell
import "spaces/movies"
FloatingWindow {
 implicitWidth:1440;implicitHeight:900
 MediaBrowser {id:page;anchors.fill:parent;active:true}
 property int stage:0
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 Timer {interval:100;repeat:true;running:true;onTriggered:{try{
  if(stage===5){
   if(page.titles.length!==1)return;
   if(page.titles[0].id!=="199"||page.titles[0].reads!==2)throw Error("lost interrupted search");
   page.active=false;page.active=true;stage++;return;
  }
  if(stage>=6){
   if(page.loading||page.titles[0].reads!==2)throw Error("restore repeated a completed search");
   if(++stage===12){console.log("DISPLAY_PASS");Qt.quit();}
   return;
  }
  if(page.fetchingPosters||page.titles.length!==(stage===1?1:200))return;
  if(page.titles[0].reads!==1)throw Error("duplicate library read");
  if(stage===0){
   if(!page.titles[1].poster)return;
   if(page.titles[100].poster||page.posterAttempts.size>20)throw Error("offscreen work");
   page.searchOpen=true;find(page,"mediaSearch").text="Film 0";stage++;
  }else if(stage===1){
   if(page.titles[0].id!=="0")throw Error("wrong result");
   find(page,"mediaSearch").clear();stage++;
  }else if(stage===2){
   if(!page.titles[1].poster)throw Error("lost artwork after clearing search");
   page.active=false;page.gridMode=true;page.catalogueFocus.positionViewAtEnd();stage++;
  }else if(stage===3){
   if(page.localTitles||page.posterAttempts.has("199"))throw Error("hidden library work");
   page.active=true;page.catalogueFocus.positionViewAtEnd();stage++;
  }else if(page.titles[199].poster){
   if(page.titles[100].poster)throw Error("unseen poster loaded");
   find(page,"mediaSearch").text="Film 199";
   page.active=false;page.active=true;stage++;
  }
 }catch(e){console.error("DISPLAY_FAIL",e);Qt.quit();}}}
 Timer {interval:5000;running:true;onTriggered:{console.error("DISPLAY_FAIL",stage,page.error,page.posterAttempts.size);Qt.quit();}}
}""",
            setup=local_setup,
        )

    def test_release_note_only_shows_known_upcoming_dates(self):
        def release_setup(root):
            setup(root)
            from spaces.movies.backend import Backend

            backend = Backend(
                root / 'config/quickshell/desktop/spaces/movies/media.json',
                root / 'data/quickshell/desktop/spaces/movies',
                root / 'cache',
            )
            # Artwork cached before a detail refresh cannot restore obsolete dates.
            movie = backend.get('title:tt001') | {
                'releaseDates': {'home': '2099-01-01'}
            }
            backend.put('art:tt001', dict(title=movie, warnings=[], version=3))

        self.run_qml(
            """import QtQuick
import Quickshell
import "ui"
ShellRoot {
 InteractionState{id:interactions}
 SpaceHost{id:host;interactionState:interactions}
 property bool opened:false
 function check(value,message){if(!value)throw Error(message);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 Timer{interval:100;repeat:true;running:true;onTriggered:{try{
  if(!opened){SpaceState.open("movies",Quickshell.screens[0]);opened=true;return;}
  const page=host.currentPage;if(!page||!page.selected.id||page.busy)return;
  const note=find(page,"movieReleaseNote");check(note,"release note missing");
  page.releaseToday="2026-12-01";
  function dates(value){page.selected=Object.assign({},page.selected,{releaseDates:value});}
  check(!note.visible&&!note.text,"missing dates produced a notice");
  dates({first:"1980-01-01",theatrical:"1980-02-01"});
  check(!note.visible&&!note.text,"old movie without home metadata produced a notice");
  dates({first:"2026-11-01",theatrical:"2026-11-20"});
  check(!note.visible&&!note.text,"recent theatrical release with unknown home date produced a notice");
  dates({first:"2026-12-10",theatrical:"2026-12-18"});
  check(note.visible&&note.text==="Expected theatrical release: 18 December 2026","upcoming theatrical date missing: "+note.text);
  dates({first:"2026-12-10"});
  check(note.visible&&note.text==="Expected release: 10 December 2026","upcoming first release missing");
  dates({theatrical:"2026-11-20",home:"2027-01-10"});
  check(note.visible&&note.text==="Released theatrically · Expected home release: 10 January 2027","future home date missing: "+note.text);
  page.localFiles=[{path:"/fixture.mkv",torrent:false}];
  check(!note.visible&&!note.text,"local copy still shows a release notice");
  page.localFiles=[];page.filesLoading=true;
  check(!note.visible,"notice shown before local inventory was checked");page.filesLoading=false;
  page.releaseToday="2027-01-10";
  check(!note.visible&&!note.text,"note did not expire on release day");
  page.releaseToday="2026-12-01";
  dates({theatrical:"2026-12-18",home:"2026-11-30"});
  check(!note.visible&&!note.text,"past home release did not override future theatrical date");
  dates({home:"2027-01-10"});page.kind="tv";
  check(!note.visible&&!note.text,"series shows a movie release notice");page.kind="movie";
  SpaceState.close("movies");console.log("DISPLAY_PASS");Qt.quit();
 }catch(error){console.error("DISPLAY_FAIL",String(error));Qt.quit();}}}
 Timer{interval:9000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout");Qt.quit();}}
}""",
            setup=release_setup,
        )

    def test_notifications_keep_torrent_review_and_report_completion_once(self):
        def notification_setup(root):
            setup(root)
            (root / 'spaces/movies/torrent_backend.py').write_text(
                'import json,sys\n'
                "job=dict(id='fixture-job',titleId='tt001',kind='movie',title='Fixture movie',"
                "status='imported',active=False,progress=1,total=100,downloaded=100)\n"
                'for line in sys.stdin:\n'
                " r=json.loads(line);print(json.dumps(dict(id=r['id'],error='Fixture queue failure') if r['op']=='queue' else dict(id=r['id'],result=[job] if r['op']=='jobs' else [])),flush=True)\n"
            )

        self.run_qml(
            """import QtQuick
import QtTest
import Quickshell
import "ui"
ShellRoot {
 InteractionState{id:interactions}
 SpaceHost{id:host;interactionState:interactions}
 TestCase{id:input;when:false;parent:host.contentItem}
 property int step:0
 property int notifications:0
 function check(value,message){if(!value)throw Error(message);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 Timer{interval:100;repeat:true;running:true;onTriggered:{try{
  if(step===0){SpaceState.open("movies",Quickshell.screens[0]);step++;return;}
  const page=host.currentPage;if(!page||!page.selected.id||page.busy)return;
  const service=find(page,"torrentService"), search=find(page,"torrentSearch");
  const panel=Array.from(search.data).find(item=>item.objectName==="downloadJobsPanel");
  if(step===1){
   if(service.jobsLoading||!service.jobsLoaded)return;
   service.deliverNotification=()=>notifications++;
   service.jobs=[{id:"fixture-job",titleId:"tt001",kind:"movie",title:"Fixture movie",status:"downloading",active:true,progress:.5,total:100,downloaded:50}];
   check(panel.shownJobs.length===1&&panel.shownJobs[0].state==="running"&&panel.shownJobs[0].deleteAvailable,"torrent progress missing from notifications");
   service.refreshJobs();step++;return;
  }
  if(step===2){
   if(service.jobsLoading)return;
   check(notifications===1&&panel.shownJobs[0].state==="finished","completion notification missing");
   service.refreshJobs();step++;return;
  }
  if(step===3){
   if(service.jobsLoading)return;
   check(notifications===1,"completion notification repeated");
   service.jobs=[{id:"fixture-job",titleId:"tt001",kind:"movie",title:"Fixture movie",status:"review",active:false,progress:1,message:"Choose a file"}];
   if(!panel.visible)input.mouseClick(find(page.toolbarTarget,"mediaNotificationsButton"));
   check(panel.visible&&panel.width<=430&&panel.shownJobs[0].actionLabel==="Review files","review action missing");
   panel.actionRequested(panel.shownJobs[0]);
   check(!panel.visible&&page.tab==="torrent"&&search.reviewJobId==="fixture-job","review action did not open Find");
   search.queue({url:"magnet:?xt=fixture"});step++;return;
  }
  if(step===4){
   if(service.pendingDownloads)return;
   check(notifications===2&&panel.shownJobs.some(job=>job.error==="Fixture queue failure")&&!search.error,"torrent start failure was not reported as a notification");
   SpaceState.close("movies");console.log("DISPLAY_PASS");Qt.quit();
  }
 }catch(error){console.error("DISPLAY_FAIL",String(error));Qt.quit();}}}
 Timer{interval:9000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout",step);Qt.quit();}}
}""",
            setup=notification_setup,
        )

    def test_catalogue_enter_uses_the_current_watch_choice_once(self):
        def playback_setup(root):
            setup(root)
            (root / 'spaces/movies/backend.py').write_text(
                """import sys,time
sys.path.insert(0,%r)
from spaces.movies.backend import Backend
from spaces.movies.worker import serve
backend=Backend()
plays=0
def handle(request):
 global plays
 if request['op']=='play':
  plays+=1;number=plays;time.sleep(.15)
  raise ValueError(f"fixture {number} online={request['online']} provider={request['provider']}")
 return backend.handle(request)
serve(handle,workers=8)
"""
                % str(support.DESKTOP)
            )

        self.run_qml(
            """import QtQuick
import QtTest
import Quickshell
import "ui"
ShellRoot {
 id:root
 property int stage:0
 property double blockedAt:0
 InteractionState{id:interactions}
 SpaceHost{id:host;interactionState:interactions}
 TestCase{id:input;when:false;parent:host.contentItem}
 function check(value,message){if(!value)throw Error(message);}
 Timer{interval:50;repeat:true;running:true;onTriggered:{try{
  if(stage===0){SpaceState.open("movies",Quickshell.screens[0]);stage++;return;}
  const page=host.currentPage;if(!page||!page.selected.id||page.busy)return;
  const view=page.catalogueFocus;
  if(stage===1){
   page.gridMode=false;page.providers=["First provider","Second provider"];
   page.applyLocalFiles([{path:"/nonexistent/fixture.mkv",torrent:false}]);page.watchIndex=0;
   stage++;return;
  }
  if(stage===2){
   view.forceActiveFocus();input.keyClick(Qt.Key_Return);
   check(page.playLoading,"rail A did not start Watch locally");
   input.keyClick(Qt.Key_Return);stage++;return;
  }
  if(stage===3){
   check(page.detailError==="fixture 1 online=False provider=0","local choice or busy guard failed: "+page.detailError);
   page.activateCatalogue(view.currentItem.title,true);
   check(!page.playLoading,"auto-repeat started playback");
   page.gridMode=true;page.watchIndex=2;stage++;return;
  }
  if(stage===4){
   view.forceActiveFocus();input.keyClick(Qt.Key_Enter);
   check(page.playLoading,"grid A did not start Watch online");stage++;return;
  }
  if(stage===5){
   check(page.detailError==="fixture 2 online=True provider=1","selected online provider was replaced: "+page.detailError);
   page.applyLocalFiles([]);view.forceActiveFocus();input.keyClick(Qt.Key_Return);
   check(page.playLoading,"online-only movie did not start");stage++;return;
  }
  if(stage===6){
   check(page.detailError==="fixture 3 online=True provider=0","online-only choice failed: "+page.detailError);
   page.providers=[];input.keyClick(Qt.Key_Return);blockedAt=Date.now();stage++;return;
  }
  if(Date.now()-blockedAt<250)return;
  check(!page.playLoading&&page.detailError==="fixture 3 online=True provider=0","disabled Watch action started playback");
  SpaceState.close("movies");console.log("DISPLAY_PASS");Qt.quit();
 }catch(e){console.error("DISPLAY_FAIL",stage,e);Qt.quit();}}}
 Timer{interval:8000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout",root.stage);Qt.quit();}}
}""",
            setup=playback_setup,
        )

    def test_primary_tabs_restore_catalogue_focus_for_controller_and_keyboard(self):
        self.run_qml(
            """import QtQuick
import QtTest
import Quickshell
import "ui"
ShellRoot {
 id:root
 property int stage:0
 InteractionState{id:interactions}
 SpaceHost{id:host;interactionState:interactions}
 TestCase{id:input;when:false;parent:host.contentItem}
 function check(value,message){if(!value)throw Error(message);}
 Timer{interval:80;repeat:true;running:true;onTriggered:{try{
  if(stage===0){SpaceState.open("movies",Quickshell.screens[0]);stage++;return;}
  const page=host.currentPage;if(!page||page.loading||!page.titles.length)return;
  if(stage===1){
   check(page.navigationTabs.length===3,"primary tabs not exposed");
   host.stepTab(-1);check(page.localMode,"left bumper did not select My Library");
   host.stepTab(1);check(!page.localMode&&!page.favorites,"right bumper did not return to Browse");
   stage++;return;
  }
  check(page.catalogueFocus.activeFocus,"Browse kept toolbar focus");
  check(page.catalogueFocus.currentIndex>=0,"Browse has no keyboard selection");
  input.keyClick(Qt.Key_Right);
  check(page.catalogueFocus.activeFocus,"stick left the catalogue immediately");
  SpaceState.close("movies");console.log("DISPLAY_PASS");Qt.quit();
 }catch(e){console.error("DISPLAY_FAIL",stage,e);Qt.quit();}}}
 Timer{interval:7000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout",root.stage);Qt.quit();}}
}""",
            setup=setup,
        )

    def test_header_refresh_scans_library_and_reviews_only_unidentified_files(
        self,
    ):
        def refresh_setup(root):
            setup(root)
            (
                root / 'spaces/movies/torrent_backend.py'
            ).write_text("""import json,sys,time
scans=0
for line in sys.stdin:
 r=json.loads(line);op=r['op']
 if op=='scan':
  assert not r.get('path'),r
  time.sleep(.15);scans+=1
  result=dict(imported=[],review=[] if scans==1 else [dict(token='ronja',path='/Series/Ronja/01_02.mkv',guess=dict(title='Ronja',season=1,episode=1,episodeEnd=2),reason='Choose the matching catalogue title.')],limited=False)
 elif op=='scan_lookup':result=[dict(id='ronja',kind=r.get('kind','tv'),title='Ronja',year='2014')]
 elif op=='scan_import':
  if 'season' in r:assert (r['season'],r['episode'],r['episodeEnd'])==(1,1,2),r
  result=dict(path='/Series/Ronja/Season 01/S01E01E02.mkv',removedTokens=['ronja'])
 else:result=[]
 print(json.dumps(dict(id=r['id'],result=result)),flush=True)
""")
            (root / 'spaces/movies/backend.py').write_text("""import json,sys
for line in sys.stdin:
 r=json.loads(line);op=r['op'];title=dict(id='fixture',kind=r.get('kind','movie'),title='Refreshed' if r.get('refresh') else 'Saved',year='2024',poster='',backdrop='',query=r.get('query'),genre=r.get('filters',{}).get('genre'))
 if op=='init':result=dict(providers=[],episodeProviders=[],animeProviders=[],genres=[])
 elif op=='local_titles':result=dict(items=[])
 elif op in ('browse','snapshot'):result=dict(items=[title],next='')
 elif op=='details':result=r['title']
 elif op=='artwork':result=dict(title=r['title'],warnings=[])
 elif op=='personal':result=dict(favorite=False,note='',url='')
 elif op=='local_files':result=[]
 elif op=='episodes':result=dict(seasons=[],items=[])
 else:result={}
 print(json.dumps(dict(id=r['id'],result=result)),flush=True)
""")

        for kind in ('movie', 'tv'):
            with self.subTest(kind=kind):
                self.run_qml(
                    """import QtQuick
import QtTest
import Quickshell
import "spaces/movies"
FloatingWindow {
 id:root
 implicitWidth:1440;implicitHeight:900
 MediaBrowser {id:page;anchors.fill:parent;active:true;kind:MEDIA_KIND}
 TestCase {id:input;when:false;parent:root.contentItem}
 property int step:0
 function check(value,message){if(!value)throw new Error(message);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 function click(item){input.mouseClick(item,item.width/2,item.height/2);}
 Timer {id:driver;interval:60;running:true;repeat:false;onTriggered:{try{
  if(page.loading||!page.titles.length&&root.step<2)return;
  const toolbar=find(page,"movieToolbar"),refresh=find(toolbar,"refreshButton");
  if(root.step===0){
   check(find(toolbar,"mediaLibraryTab").text==="My Library"&&find(toolbar,"mediaBrowseTab").text==="Browse","inconsistent library/browse labels");
   check(refresh.iconName==="refresh-cw"&&refresh.x>find(toolbar,"mediaFavoritesTab").x,"Refresh is not a right-hand icon");
   check(!toolbar.children.some(item=>item.text==="Scan"),"Scan still sits beside navigation");
   page.searchOpen=true;find(toolbar,"mediaSearch").text="fixture";page.filters={genre:"Drama"};click(refresh);root.step++;return;
  }
  if(root.step===1){
   check(page.titles[0].title==="Refreshed"&&page.titles[0].query==="fixture"&&page.titles[0].genre==="Drama","Refresh did not bypass the cache with current search/filters");
   click(find(toolbar,"mediaLibraryTab"));root.step++;return;
  }
  if(root.step===2){
   check(page.localMode&&!page.scanOpen,"library tab opened the scanner");
   click(refresh);
   check(page.localScan.scanning&&!page.scanOpen,"Refresh did not scan directly");
   root.step++;return;
  }
  if(root.step===3){
   if(page.localScan.scanning)return;
   check(!page.scanOpen,"A matched scan opened review");
   click(refresh);root.step++;return;
  }
  if(root.step===4){
   if(page.localScan.scanning||!page.scanOpen)return;
   const scan=page.localScan;
   check(scan.review.length===1&&!scan.showScanControls,"Review has scan path controls");
   check(find(page,"catalogueGrid").visible===page.gridMode,"Review replaced the catalogue");
   check(page.dismissTransient()&&!page.scanOpen&&page.searchOpen,"Escape did not dismiss review before search");
   page.scanPopup.open();scan.choose(scan.review[0]);root.step++;return;
  }
  if(root.step===5){
   const scan=page.localScan;
   if(scan.matching||!scan.matches.length)return;
   if(page.kind==="tv")check(find(scan,"scanSeason").text==="1"&&find(scan,"scanEpisode").text==="1-2","Episode range missing in review");
   scan.selectedMatch=scan.matches[0];click(find(scan,"scanImport"));root.step++;return;
  }
  if(root.step===6){
   if(page.localScan.importing)return;
   check(!page.scanOpen&&!page.localScan.review.length&&!page.localScan.error,"Import did not finish and close review");
   console.log("DISPLAY_PASS");Qt.quit();
  }
 }catch(error){console.error("DISPLAY_FAIL",error);Qt.quit();}finally{driver.restart();}}}
 Timer {interval:6000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout",root.step);Qt.quit();}}
}""".replace('MEDIA_KIND', '"' + kind + '"'),
                    setup=refresh_setup,
                )

    def test_real_host_hide_restore_close_and_native_page(self):
        self.run_qml(
            """import QtQuick
import QtQuick.Controls
import QtTest
import Quickshell
import "ui"
import "drawers"
ShellRoot {
 id:root
 InteractionState { id:interactions }
 SpaceHost { id:host; interactionState:interactions }
 QtObject { id:mockSession
  property var state:({capabilities:{},scheduledShutdown:""})
  property bool busy:false
  property string error:""
  property bool sleepPaused:false
  property bool lockingPaused:false
  property bool pausesAvailable:false
  function refresh(){}
 }
 FloatingWindow { id:drawerWindow;implicitWidth:480;implicitHeight:900;visible:false
  SpacesDrawer { id:drawer;anchors.fill:parent;active:drawerWindow.visible;screen:Quickshell.screens[0];service:mockSession }
 }
 property int step:0
 property var retained:null
 TestCase { id:input; when:false; parent:host.contentItem }
 function check(value,message){if(!value)throw new Error(message);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 Timer { id:driver;interval:100;running:true;repeat:false;onTriggered:{try{
  if(root.step===0){check(SpaceState.open("movies",Quickshell.screens[0]),"open failed");root.step++;return;}
  if(root.step===1){
   if(!host.currentPage||host.currentPage.loading||host.currentPage.titleLoading)return;
   check(host.currentPage.titles.length===1,"cached catalogue missing");
   const toolbar=find(host.contentItem,"movieToolbar");
   const hideButton=find(host.contentItem,"hideSpace");
   check(Math.abs(toolbar.mapToItem(host.contentItem,0,0).y+toolbar.height/2-hideButton.mapToItem(host.contentItem,0,0).y-hideButton.height/2)<1,"toolbar is not beside hide button");
   check(toolbar.x>=0&&toolbar.width===host.currentPage.toolbarTarget.width,"toolbar escaped its host slot");
   root.retained=host.currentPage;host.currentPage.searchOpen=true;
   host.escapeHandler();check(host.opened&&!host.currentPage.searchOpen,"Escape priority failed");
   host.currentPage.filtersOpen=true;
   const genre=find(host.contentItem,"genrePicker");genre.popup.open();input.wait(50);
   host.escapeHandler();check(host.opened&&!genre.popup.visible&&host.currentPage.filtersOpen,"popup Escape hid space");
   host.escapeHandler();check(host.opened&&!host.currentPage.filtersOpen,"filter Escape hid space");
   host.currentPage.gridMode=true;
   host.currentPage.save({favorite:true});
   const gallery=Array.from(host.currentPage.data).find(item=>item.objectName==="movieGallery");
   check(gallery,"gallery missing");gallery.show([],0,"Fixture");input.wait(50);
   const hide=find(host.contentItem,"hideSpace");input.mouseClick(hide,hide.width/2,hide.height/2);
   check(!host.opened&&!gallery.visible&&SpaceState.runningIds.includes("movies"),"gallery blocked hide or hide destroyed instance");
   check(!toolbar.visible,"hidden page kept its toolbar active");
   root.step++;return;
  }
  if(root.step===2){
   check(SpaceState.open("movies",Quickshell.screens[0]),"restore failed");
   check(host.currentPage===root.retained,"restore recreated page");
   check(host.currentPage.titles.length===1&&host.currentPage.gridMode,"state lost");
   host.dismiss();drawerWindow.visible=true;input.wait(50);
   const close=find(drawer,"closeSpace:movies");check(close.visible,"running close absent");
   const entry=find(drawer,"space:movies");
   const highlight=find(drawer,"spaceRowHighlight:movies");
   input.mouseMove(entry,entry.width/2,entry.height/2);input.wait(30);
   check(highlight.color===Theme.accentSurface,"entry did not highlight its row");
   input.mouseMove(close,close.width/2,close.height/2);input.wait(30);
   check(highlight.color===Theme.accentSurface,"hovering X lost the row highlight");
   check(highlight.width>=entry.width+close.width,"row highlight excludes X");
   input.mouseClick(close,close.width/2,close.height/2);
   check(!host.opened&&!SpaceState.runningIds.length&&drawerWindow.visible,"drawer close opened Space or kept running state");
   drawerWindow.visible=false;
   root.step++;return;
  }
  if(root.step===3){check(!host.currentPage,"close kept page");check(!find(host.contentItem,"movieToolbar"),"close left a toolbar behind");SpaceState.open("movies",Quickshell.screens[0]);root.step++;return;}
  if(root.step===4){if(!host.currentPage||host.currentPage.loading)return;if(!host.currentPage.personal.favorite)return;check(host.currentPage!==root.retained,"fresh open reused disposed page");const favorite=find(host.currentPage,"mediaFavorite");check(favorite.highlighted&&favorite.iconName==="star-filled"&&favorite.text==="Remove favorite","Movies favorite state is inconsistent");SpaceState.close("movies");console.log("DISPLAY_PASS");Qt.quit();}
 }catch(e){console.error("DISPLAY_FAIL",e);Qt.quit();}finally{driver.start();}} }
 Timer { interval:12000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout");Qt.quit();} }
}""",
            setup=setup,
        )

    def test_tab_loading_survives_late_responses_and_tracks_the_visible_tab(self):
        def delayed_setup(root):
            setup(root)
            # Use the real transport and backend with deterministic delayed reads.
            (root / 'spaces/movies/backend.py').write_text(
                """import sys,time
sys.path.insert(0, %r)
from spaces.movies.backend import Backend
from spaces.movies.worker import serve
backend=Backend()
def handle(request):
 op=request['op']
 if op=='watch':time.sleep(0.2);return []
 if op=='spoilers':time.sleep(0.7);return {'text':'Fixture spoiler'}
 if op=='collections':time.sleep(0.3);return {'sections':[]}
 if op=='person':time.sleep(0.3);return {'name':'Fixture actor','credits':[]}
 return backend.handle(request)
serve(handle)
"""
                % str(support.DESKTOP)
            )

        self.run_qml(
            """import QtQuick
import QtQuick.Controls
import Quickshell
import "ui"
ShellRoot {
 id:root
 InteractionState { id:interactions }
 SpaceHost { id:host;interactionState:interactions }
 property int step:0
 property double requestedAt:0
 function check(value,message){if(!value)throw new Error(message);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 Timer { interval:40;running:true;repeat:true;onTriggered:{try{
  if(root.step===0){SpaceState.open("movies",Quickshell.screens[0]);root.step++;return;}
  const page=host.currentPage;
  if(!page||page.loading||page.titleLoading)return;
  const status=find(host.contentItem,"movieLoadingIndicator");const spinner=status;
  if(root.step===1){page.extra("watch");check(status.visible&&spinner.running,"Services has no spinner");page.extra("spoilers");root.requestedAt=Date.now();root.step++;return;}
  if(root.step===2){
   if(Date.now()-root.requestedAt<350)return;
   check(page.tab==="spoilers"&&status.visible&&spinner.running,"older Services response hid the Spoilers spinner");
   page.tab="overview";check(!status.visible,"inactive tab spinner leaked");
   page.tab="spoilers";check(status.visible,"returning to pending tab lost spinner");root.step++;return;
  }
  if(root.step===3){if(page.extraLoading)return;check(page.spoiler==="Fixture spoiler"&&!status.visible,"finished Spoilers kept spinner");page.openCollections(false);check(status.visible,"Collections has no spinner");root.step++;return;}
  if(root.step===4){if(page.collectionsLoading)return;check(!status.visible,"finished Collections kept spinner");page.showPerson({id:"fixture",name:"Fixture actor"});check(status.visible,"filmography has no spinner");root.step++;return;}
  if(root.step===5){if(page.extraLoading)return;check(!status.visible,"finished filmography kept spinner");SpaceState.close("movies");console.log("DISPLAY_PASS");Qt.quit();}
 }catch(e){console.error("DISPLAY_FAIL",e);Qt.quit();}} }
 Timer {interval:12000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout");Qt.quit();}}
}""",
            setup=delayed_setup,
        )

    def test_gallery_spinner_and_artwork_cache_survive_delegate_recreation(self):
        def cache_setup(root):
            setup(root)
            (root / 'spaces/movies/image_cache.py').write_text(
                """import io,sys,time
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,%r)
from spaces.movies.image_cache import ArtworkCache
from spaces.movies.worker import serve
counter=Path(%r)
class Response(io.BytesIO):headers={'Content-Type':'image/svg+xml'}
def download(*args,**kwargs):
 counter.write_text(str(int(counter.read_text())+1) if counter.exists() else '1')
 time.sleep(.15)
 return Response(b'<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64"><rect width="64" height="64" fill="red"/></svg>')
with patch('spaces.movies.image_cache.urllib.request.urlopen',side_effect=download):
 serve(ArtworkCache().handle)
"""
                % (str(support.DESKTOP), str(root / 'downloads'))
            )

        self.run_qml(
            """import QtQuick
import Quickshell
import Quickshell.Io
import "ui"
import "spaces/movies"
ShellRoot {
 id:root
 property int step:0
 property int waited:0
 FloatingWindow { id:window;implicitWidth:800;implicitHeight:600;visible:true
  Loader { id:gallery;anchors.fill:parent;sourceComponent:Component{ImageGallery{}} }
  Loader { id:poster;active:false;sourceComponent:Component{CrossfadeImage{width:120;height:180;imageWidth:400;source:"https://fixture.invalid/image"}} }
 }
 FileView {id:counter;path:Qt.resolvedUrl("downloads").toString().replace("file://","");blockLoading:true;printErrors:false}
 function check(v,m){if(!v)throw new Error(m);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 Timer {interval:40;running:true;repeat:true;onTriggered:{try{
  if(root.step===0){gallery.item.show([{url:"https://fixture.invalid/image"}],0,"Fixture");root.step++;return;}
  if(root.step===1||root.step===3){
   const image=find(gallery.item.contentItem,"galleryImage");
   if(image.loadStatus!==Image.Ready)return;
   const spinner=find(gallery.item.contentItem,"gallerySpinner");
   check(!spinner.visible&&!spinner.running,"gallery spinner remained after image decoded");
   counter.reload();check(counter.text()==="1","artwork was downloaded again");
   gallery.item.close();gallery.active=false;
   if(root.step===3){check(ImageCache.consumers===0,"cache worker has remaining owners");root.step=4;return;}
   root.step++;return;
  }
  if(root.step===2){gallery.active=true;gallery.item.show([{url:"https://fixture.invalid/image"}],0,"Fixture again");root.step++;return;}
  if(root.step===4){poster.active=true;root.step++;return;}
  if(root.step===5){
   if(!poster.item.hasImage||poster.item.loading)return;
   const image=find(poster.item,poster.item.frontIsA ? "imageA" : "imageB");
   check(image.sourceSize.width<=180,"poster was decoded larger than its on-screen size");
   counter.reload();check(counter.text()==="1","recreated poster made another download");
   poster.active=false;check(ImageCache.consumers===0,"poster kept cache alive after close");console.log("DISPLAY_PASS");Qt.quit();
  }
 }catch(e){console.error("DISPLAY_FAIL",e);Qt.quit();}}}
 Timer{interval:12000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout");Qt.quit();}}
}""",
            setup=cache_setup,
        )

    def test_movie_has_one_spinner_until_images_and_inventory_finish(self):
        def delayed_setup(root):
            setup(root)
            (root / 'art.svg').write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" width="160" height="240"><rect width="160" height="240" fill="orange"/></svg>'
            )
            (root / 'spaces/movies/backend.py').write_text(
                """import sys,time
sys.path.insert(0,%r)
from spaces.movies.backend import Backend
from spaces.movies.worker import serve
backend=Backend()
def handle(request):
 op=request['op']
 if op=='personal':time.sleep(.65 if request['title']['id']=='tt001' else .1)
 if op=='local_files':time.sleep(1.5 if request['title']['id']=='tt001' else .1)
 if op in ('details','artwork'):
  time.sleep(.1)
  title=dict(request['title'],plot='Fixture synopsis',logo='https://fixture.invalid/'+request['title']['id']+'/logo',backdrop='https://fixture.invalid/'+request['title']['id']+'/backdrop')
  return {'title':title,'warnings':[]} if op=='artwork' else title
 return backend.handle(request)
serve(handle,workers=8)
"""
                % str(support.DESKTOP)
            )
            (root / 'spaces/movies/image_cache.py').write_text(
                """import sys,time
sys.path.insert(0,%r)
from spaces.movies.worker import serve
def handle(request):
 time.sleep(.35 if request['url'].endswith('logo') else .8)
 return %r
serve(handle)
"""
                % (str(support.DESKTOP), (root / 'art.svg').as_uri())
            )

        self.run_qml(
            """import QtQuick
import Quickshell
import "ui"
ShellRoot {
 id:root
 InteractionState {id:interactions}
 SpaceHost {id:host;interactionState:interactions}
 property int step:0
 property bool sawImagesLoading:false
 property bool sawFinalInventory:false
 function check(v,m){if(!v)throw new Error(m);}
 function inspect(item){
  let count=item.visible&&item.running===true&&item.foreground!==undefined&&item.track!==undefined ? 1 : 0;
  check(!(item.visible&&typeof item.text==="string"&&/^Loading(?:[ .…]|$)/.test(item.text)),"loading text is visible");
  for(const child of item.children??[])count+=inspect(child);
  return count;
 }
 Timer {interval:30;running:true;repeat:true;onTriggered:{try{
  if(root.step===0){SpaceState.open("movies",Quickshell.screens[0]);root.step++;return;}
  const page=host.currentPage;if(!page||!page.selected.id)return;
  if(root.step===1&&!page.detailLoading&&!page.artworkLoading&&!page.personalLoading&&page.filesLoading)root.sawFinalInventory=true;
  if(root.step===2&&!page.detailLoading&&!page.artworkLoading&&!page.personalLoading&&!page.filesLoading&&page.titleLoading)root.sawImagesLoading=true;
  check(inspect(host.contentItem)===(page.busy?1:0),"movie has duplicate or missing spinners");
  if(page.busy)return;
  check(!page.filesLoading&&!page.personalLoading,"spinner disappeared before inventory finished");
  if(root.step===1){check(root.sawFinalInventory,"did not observe final inventory request");page.selectTitle({id:"tt002",kind:"movie",title:"Next movie"});root.step++;return;}
  check(root.sawImagesLoading,"spinner did not wait for artwork to decode");
  SpaceState.close("movies");console.log("DISPLAY_PASS");Qt.quit();
 }catch(e){console.error("DISPLAY_FAIL",e);Qt.quit();}}}
 Timer{interval:12000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout");Qt.quit();}}
}""",
            setup=delayed_setup,
        )

    def test_backdrop_uses_current_poster_for_slow_failed_and_superseded_images(self):
        def backdrop_setup(root):
            for name, color in [
                ('old', 'red'),
                ('poster', 'orange'),
                ('next-poster', 'green'),
            ]:
                (root / (name + '.svg')).write_text(
                    '<svg xmlns="http://www.w3.org/2000/svg" width="160" height="240"><rect width="160" height="240" fill="%s"/></svg>'
                    % color
                )
            (root / 'spaces/movies/image_cache.py').write_text(
                """import sys,time
sys.path.insert(0,%r)
from spaces.movies.worker import serve
def handle(request):
 url=request['url']
 time.sleep(1.5 if 'slow' in url else .04)
 if 'failed' in url:raise ValueError('Fixture image unavailable')
 return %r
serve(handle)
"""
                % (str(support.DESKTOP), (root / 'old.svg').as_uri())
            )

        self.run_qml(
            """import QtQuick
import Quickshell
import "spaces/movies"
ShellRoot {
 id:root
 property int step:0
 property double started:0
 property bool sawPoster:false
 FloatingWindow {id:window;implicitWidth:800;implicitHeight:600;visible:true
  MovieBackdrop {id:backdrop;anchors.fill:parent;ownerKey:"old";source:Qt.resolvedUrl("old.svg");poster:Qt.resolvedUrl("poster.svg")}
 }
 Connections {target:backdrop;function onUsingPosterChanged(){if(backdrop.usingPoster)root.sawPoster=true;}}
 function check(v,m){if(!v)throw new Error(m);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 function switchTo(key,url,poster){backdrop.ownerKey=key;backdrop.poster=Qt.resolvedUrl(poster);backdrop.source=url;root.started=Date.now();root.sawPoster=false;}
 Timer {interval:30;running:true;repeat:true;onTriggered:{try{
  const image=find(backdrop,"movieBackdropImage"),poster=find(backdrop,"moviePosterBackdrop");
  if(root.step===0){if(!image.hasImage||backdrop.loading)return;switchTo("fast","https://fixture.invalid/fast","poster.svg");root.step++;return;}
  if(root.step===1){if(image.transitioning||image.displayedSource.toString()!==backdrop.source.toString())return;check(!root.sawPoster,"fast backdrop unnecessarily showed poster");switchTo("slow","https://fixture.invalid/slow","next-poster.svg");root.step++;return;}
  if(root.step===2){if(Date.now()-root.started<150)return;check(image.hasImage&&!backdrop.usingPoster,"old backdrop lost transition grace");root.step++;return;}
  if(root.step===3){if(Date.now()-root.started<1200)return;check(backdrop.usingPoster&&!image.hasImage&&backdrop.loading,"slow backdrop did not yield to poster");check(poster.displayedSource.toString().endsWith("next-poster.svg"),"fallback shows another movie's poster");root.step++;return;}
  if(root.step===4){if(backdrop.loading||!image.hasImage)return;check(!backdrop.usingPoster&&image.displayedSource.toString()===backdrop.source.toString(),"ready backdrop did not replace poster");switchTo("obsolete","https://fixture.invalid/slow-obsolete","poster.svg");root.step++;return;}
  if(root.step===5){if(Date.now()-root.started<1200)return;check(backdrop.usingPoster,"superseded request kept old backdrop");switchTo("latest","https://fixture.invalid/latest","next-poster.svg");root.step++;return;}
  if(root.step===6){if(Date.now()-root.started<1100)return;check(image.displayedSource.toString()===backdrop.source.toString()&&!backdrop.loading,"late obsolete image replaced latest backdrop");switchTo("missing","","poster.svg");root.step++;return;}
  if(root.step===7){if(Date.now()-root.started<1200)return;check(backdrop.usingPoster&&!image.hasImage&&!backdrop.loading,"missing backdrop did not use poster");check(image.opacity*image.imageOpacity+poster.opacity*poster.imageOpacity>.65,"fallback transition dipped to black");switchTo("failed","https://fixture.invalid/failed","poster.svg");root.step++;return;}
  if(root.step===8){if(Date.now()-root.started<2400||backdrop.loading)return;check(backdrop.usingPoster&&!image.hasImage,"failed backdrop lost poster fallback");check(poster.displayedSource.toString().endsWith("/poster.svg"),"failed backdrop has wrong fallback");console.log("DISPLAY_PASS");Qt.quit();}
 }catch(e){console.error("DISPLAY_FAIL",e);Qt.quit();}}}
 Timer{interval:12000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout");Qt.quit();}}
}""",
            setup=backdrop_setup,
        )

    def test_rail_preference_and_requests_pending_across_refresh_or_empty_views(self):
        def pending_setup(root):
            setup(root)
            # QSettings returns INI booleans as strings once read from disk.
            (root / 'config/quickshell/desktop/spaces/movies/media-ui.ini').write_text(
                '[catalogue]\ngrid=false\n'
            )
            (root / 'spaces/movies/backend.py').write_text(
                """import sys,time
sys.path.insert(0,%r)
from spaces.movies.backend import Backend
from spaces.movies.worker import serve
backend=Backend()
def handle(request):
 op=request['op']
 if op=='play':time.sleep(.6);raise ValueError('Fixture player unavailable')
 if op=='watch':time.sleep(.6);return [{'name':'Fixture service','url':'https://fixture.invalid/watch'}]
 if op in ('details','artwork') and request.get('refresh'):
  title=dict(request['title'],plot='Refreshed synopsis')
  return {'title':title,'warnings':[]} if op=='artwork' else title
 return backend.handle(request)
serve(handle,workers=8)
"""
                % str(support.DESKTOP)
            )

        self.run_qml(
            """import QtQuick
import Quickshell
import "ui"
ShellRoot {
 id:root
 InteractionState {id:interactions}
 SpaceHost {id:host;interactionState:interactions}
 property int step:0
 property double started:0
 function check(v,m){if(!v)throw new Error(m);}
 Timer {interval:40;running:true;repeat:true;onTriggered:{try{
  if(root.step===0){SpaceState.open("movies",Quickshell.screens[0]);root.step++;return;}
  const page=host.currentPage;
  if(!page||!page.selected.id&&root.step<3)return;
  if(root.step===1){
   if(page.busy)return;
   check(!page.gridMode,"saved rail preference restored as grid");
   page.play(null,true);page.extra("watch");page.refreshTitle();
   check(page.playLoading&&page.extraLoading,"requests did not start");root.step++;return;
  }
  if(root.step===2){
   if(page.busy)return;
   check(page.selected.plot==="Refreshed synopsis","refresh did not apply");
   check(page.detailError==="Fixture player unavailable","refresh discarded the pending player reply");
   check(page.tab==="watch"&&page.links.length===1,"refresh discarded the pending Services reply");
   page.play(null,true);page.favorites=true;page.browse(false);root.started=Date.now();root.step++;return;
  }
  if(root.step===3){
   if(page.loading||Date.now()-root.started<900)return;
   check(!page.titles.length&&!page.selected.id,"favorites fixture is not empty");
   check(!page.playLoading&&!page.busy,"abandoned player request kept the page busy");
   page.localFiles=[{path:"/nonexistent/fixture.mkv",torrent:false}];page.watchIndex=2;page.tab="subtitles";
   page.applyLocalFiles([]);
   check(page.tab==="overview"&&page.watchIndex===0,"vanished files kept their tab or watch option");
   SpaceState.close("movies");console.log("DISPLAY_PASS");Qt.quit();
  }
 }catch(e){console.error("DISPLAY_FAIL",root.step,e);Qt.quit();}}}
 Timer{interval:12000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout",root.step);Qt.quit();}}
}""",
            setup=pending_setup,
        )

    def test_recent_metadata_is_reused_and_explicit_refresh_bypasses_it(self):
        def metadata_setup(root):
            setup(root)
            (root / 'spaces/movies/backend.py').write_text("""import json,sys,time
count=0
for line in sys.stdin:
 r=json.loads(line);count+=1;time.sleep(.05)
 print(json.dumps({'id':r['id'],'result':{'networkReads':count}}),flush=True)
""")

        self.run_qml(
            """import QtQuick
import Quickshell
import "spaces/movies"
ShellRoot {
 id:root
 MediaService {id:service}
 property var results:[]
 property int step:0
 function save(value,error){if(error)throw new Error(error);root.results=root.results.concat([value.networkReads]);}
 function check(v,m){if(!v)throw new Error(m);}
 Timer{interval:30;running:true;repeat:true;onTriggered:{try{
  if(root.step===0){service.fetch("details",{title:{id:"tmdb:movie:123",tmdbId:123,kind:"movie"}},save);service.fetch("details",{title:{id:"tmdb:movie:123",tmdbId:123,kind:"movie"}},save);root.step++;return;}
  if(root.step===1){if(root.results.length<2)return;check(root.results[0]===1&&root.results[1]===1,"duplicate reads were not coalesced");service.fetch("details",{title:{id:"tt001",imdbId:"tt001",tmdbId:123,kind:"movie",plot:"enriched"}},save);root.step++;return;}
  if(root.step===2){if(root.results.length<3)return;check(root.results[2]===1,"revisiting metadata made another request");service.fetch("details",{title:{id:"tmdb:movie:123",tmdbId:123,kind:"movie"},refresh:true},save);root.step++;return;}
  if(root.step===3){if(root.results.length<4)return;check(root.results[3]===2,"explicit refresh reused old metadata");console.log("DISPLAY_PASS");Qt.quit();}
 }catch(e){console.error("DISPLAY_FAIL",e);Qt.quit();}}}
 Timer{interval:12000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout");Qt.quit();}}
}""",
            setup=metadata_setup,
        )
