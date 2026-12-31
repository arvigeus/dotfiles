"""Series uses the Movies presentation with independent workers and lifecycle."""

import json
from pathlib import Path
import sys
import tempfile
import unittest

import support
from test_movies_space import setup as movies_setup

sys.path.insert(0, str(support.DESKTOP))
from spaces.movies.backend import Backend
from spaces.movies.local import LocalLibrary


def setup(root):
    movies_setup(root)
    backend = Backend(
        root / 'config/quickshell/desktop/spaces/series/media.json',
        root / 'data/quickshell/desktop/spaces/series',
        root / 'cache',
    )
    show = dict(
        id='tt101',
        imdbId='tt101',
        kind='tv',
        title='Fixture series',
        year='2024',
        plot='A saved series',
        poster='',
        backdrop='',
        ratings=[
            dict(source='TMDB', value=84),
            dict(source='IMDb', value=7.9),
            dict(source='Rotten Tomatoes', value=90),
            dict(source='Metacritic', value=66),
        ],
    )
    backend.put(backend.browse_key('tv', '', {}, ''), dict(items=[show], next=''))
    backend.save_title(show)
    backend.put('detail:tt101', show)
    backend.put('art:tt101', dict(title=show, warnings=[], version=3))
    backend.put('episodes:' + json.dumps(['tt101', None, '']), dict(seasons=['1', '2']))
    for season in ('1', '2'):
        backend.put(
            'episodes:' + json.dumps(['tt101', season, '']),
            dict(
                items=[
                    dict(
                        season=season,
                        number=1,
                        title='Season ' + season + ' premiere',
                        plot='Fixture synopsis',
                        rating=8.25,
                        ratingSource='TMDB',
                        catalogUrl='https://example.org/catalog',
                    )
                ],
                next='',
            ),
        )


def series_backend(root):
    return Backend(
        root / 'config/quickshell/desktop/spaces/series/media.json',
        root / 'data/quickshell/desktop/spaces/series',
        root / 'cache',
    )


def worker(root, body):
    """Replace the Series metadata worker with `handle` around the real Backend."""
    (root / 'spaces/movies/backend.py').write_text(
        f"""import sys,time
sys.path.insert(0,{str(support.DESKTOP)!r})
from spaces.movies.backend import Backend
from spaces.movies.records import MediaError
from spaces.movies.worker import serve
backend=Backend()
{body}
serve(handle,errors=(MediaError,))
"""
    )


def specials(root):
    """TMDB lists Specials as season 0, before the regular seasons."""
    backend = series_backend(root)
    backend.put(
        'episodes:' + json.dumps(['tt101', None, '']), dict(seasons=['0', '1', '2'])
    )
    backend.put(
        'episodes:' + json.dumps(['tt101', '0', '']),
        dict(
            items=[dict(season='0', number=1, title='Special premiere', plot='')],
            next='',
        ),
    )
    return backend


def specials_setup(root):
    setup(root)
    specials(root)
    # Refresh announces a new season and retitles the reloaded page.
    worker(
        root,
        """def handle(request):
 if request['op']=='episodes' and request.get('refresh'):
  if request.get('season') is None:return dict(seasons=['0','1','2','3'])
  result=backend.handle(dict(request,refresh=False))
  return dict(result,items=[dict(row,title=row['title']+' refreshed') for row in result['items']])
 if request['op'] in ('details','artwork'):request=dict(request,refresh=False)
 return backend.handle(request)""",
    )


def local_setup(root):
    from PySide6.QtGui import QImage

    setup(root)
    backend = specials(root)
    artwork = QImage(160, 90, QImage.Format_RGB32)
    artwork.fill(0xFFFF0000)
    artwork.save(str(root / 'episode.png'))
    backend.put(
        'episodes:' + json.dumps(['tt101', '2', '']),
        dict(
            items=[
                dict(
                    season='2',
                    number=number,
                    title=name,
                    plot='Episode synopsis ' + str(number),
                    image=(root / 'episode.png').as_uri(),
                )
                for number, name in (
                    (1, 'Catalogue one'),
                    (2, 'Episode 2'),
                    (3, 'Missing three'),
                )
            ],
            next='',
        ),
    )
    template = 'https://example.invalid/'
    registry = backend.config_path.parent.parent / 'video' / 'providers.json'
    registry.parent.mkdir(exist_ok=True)
    registry.touch(mode=0o600)
    registry.write_text(
        json.dumps(
            dict(
                providers=[
                    dict(
                        id='episodes',
                        adapter='playback',
                        name='Episodic',
                        settings=dict(
                            series_url=template + '{imdbId}/{season}/{episode}'
                        ),
                    ),
                    dict(
                        id='page',
                        adapter='playback',
                        name='Page',
                        settings=dict(series_url=template + 'show/{imdbId}'),
                    ),
                ]
            )
        )
    )
    show = dict(
        id='tt101', imdbId='tt101', kind='tv', title='Fixture series', year='2024'
    )
    folder = root / 'Videos/Series/Fixture series (2024)/Season 02'
    folder.mkdir(parents=True)
    with LocalLibrary(backend.data).db() as db:
        for episode, name in ((2, 'Local two'), (1, 'Local one'), (4, 'Local four')):
            path = folder / f'Fixture series - S02E0{episode}.mkv'
            path.write_bytes(b'fixture')
            db.execute(
                'INSERT INTO local_files VALUES (?,?,?,?,?,?)',
                (
                    'tv',
                    'tt101',
                    2,
                    episode,
                    str(path),
                    json.dumps(show | dict(episodeTitle=name)),
                ),
            )
    # Stop at player handoff, without spawning a real external player.
    (root / 'spaces/movies/External.qml').write_text(
        'pragma Singleton\nimport QtQuick\nQtObject { function launch(command, host) {} }'
    )
    worker(
        root,
        """def handle(request):
 if request['op']=='play':
  if request['episode']==4:return dict(type='direct',command=['fixture'])
  raise MediaError(f"fixture online={bool(request.get('online'))} provider={request.get('provider')} episode={request.get('episode')}")
 if request['op']=='episodes' and request.get('season') is None:time.sleep(0.3)
 if request['op']=='episodes' and request.get('season') is not None and request.get('refresh'):raise MediaError('fixture episode metadata unavailable')
 if request['op']=='local_files':time.sleep(1)
 return backend.handle(request)""",
    )


@unittest.skipUnless(support.QS, 'Quickshell is required')
class SeriesSpaceTests(unittest.TestCase):
    run_qml = support.run_qml

    def test_library_filters_apply_saved_metadata_sort_and_reset(self):
        def setup_library(root):
            setup(root)
            backend = series_backend(root)
            poster = root / 'poster.svg'
            poster.write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" width="20" height="30"><rect width="20" height="30" fill="#123456"/></svg>'
            )
            rows = [
                dict(
                    title='Alpha',
                    year=2010,
                    genres=['Drama'],
                    countries=['United States'],
                    rating=7,
                    votes=100,
                    popularity=3,
                ),
                dict(
                    title='Beta',
                    year=2024,
                    genres=['Comedy'],
                    countries=[dict(iso_3166_1='JP')],
                    rating=8.5,
                    votes=700,
                    popularity=100,
                ),
                dict(
                    title='Gamma',
                    year=2020,
                    genres=['Drama'],
                    countries=['Japan'],
                    rating=9,
                    votes=1000,
                    popularity=20,
                ),
                dict(title='Unknown'),
            ]
            for index, values in enumerate(rows):
                identifier = f'tt{201 + index}'
                show = dict(
                    values,
                    id=identifier,
                    imdbId=identifier,
                    kind='tv',
                    poster=poster.as_uri(),
                )
                source = root / f'{identifier}.mkv'
                source.write_bytes(b'fixture')
                with LocalLibrary(backend.data).db() as db:
                    db.execute(
                        'INSERT INTO local_files VALUES (?,?,?,?,?,?)',
                        ('tv', identifier, 1, 1, str(source), json.dumps(show)),
                    )
                backend.save_title(show)
                backend.put('detail:' + identifier, show)
                backend.put(
                    'art:' + identifier, dict(title=show, warnings=[], version=3)
                )
                backend.put(
                    'episodes:' + json.dumps([identifier, None, '']),
                    dict(seasons=[]),
                )

        self.run_qml(
            """import QtQuick
import QtTest
import Quickshell
import "ui"
ShellRoot {
 id:root
 InteractionState{id:interactions}
 SpaceHost{id:host;interactionState:interactions}
 TestCase{id:input;when:false;parent:host.contentItem}
 property int step:0
 function check(value,message){if(!value)throw new Error(message);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 function applyFilters(){const toolbar=host.currentPage.toolbarTarget;const row=find(toolbar,"inlineFilters");row.contentX=Math.max(0,row.contentWidth-row.width);input.wait(20);input.mouseClick(find(toolbar,"applyFilters"));}
 Timer{interval:70;repeat:true;running:true;onTriggered:{try{
  if(step===0){SpaceState.open("series",Quickshell.screens[0]);step++;return;}
  const page=host.currentPage;if(!page||!page.initialized||page.loading)return;
  const toolbar=page.toolbarTarget;
  if(step===1){
   check(page.localMode&&page.titles.length===4,"local fixtures missing");
   const button=find(toolbar,"filtersButton");check(button.enabled,"library filters disabled");input.mouseClick(button);step++;return;
  }
  if(step===2){
   check(find(toolbar,"inlineFilters").visible,"library filters not shown");
   const genre=find(toolbar,"genrePicker");genre.currentIndex=genre.model.indexOf("Drama");applyFilters();step++;return;
  }
  if(step===3){check(page.titles.map(item=>item.title).join() === "Alpha,Gamma","genre did not filter library");page.filtersOpen=false;check(find(toolbar,"filtersButton").highlighted,"active filter is hidden after closing controls");page.filtersOpen=true;input.mouseClick(find(toolbar,"resetFilters"));step++;return;}
  if(step===4){check(page.titles.length===4,"reset lost library titles");page.filtersOpen=false;check(!find(toolbar,"filtersButton").highlighted,"reset filter remained highlighted");page.filtersOpen=true;find(toolbar,"mediaSortPicker").currentIndex=4;applyFilters();step++;return;}
  if(step===5){
   check(page.titles.map(item=>item.title).join()==="Beta,Gamma,Alpha,Unknown","release sorting or missing values wrong");
   page.filters={country:"JP",minYear:"2020",maxYear:"2023",rating:"9",votes:"900"};page.browse(false);step++;return;
  }
  if(step===6){
   check(page.titles.length===1&&page.titles[0].title==="Gamma","combined cached filters failed");
   page.filters={country:"US"};page.browse(false);step++;return;
  }
  if(step===7){
   check(page.titles.length===1&&page.titles[0].title==="Alpha","country name did not match country code");
   page.filters={minYear:"2025"};page.browse(false);step++;return;
  }
  if(step===8){
   check(!page.titles.length&&find(page,"mediaEmptyState").text==="No matching library titles.","no-match state wrong");
   input.mouseClick(find(toolbar,"resetFilters"));step++;return;
  }
  if(step===9){check(page.titles.length===4,"reset did not restore empty result");SpaceState.close("series");console.log("DISPLAY_PASS");Qt.quit();}
 }catch(error){console.error("DISPLAY_FAIL",step,String(error));Qt.quit();}}}
 Timer{interval:11000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout",step);Qt.quit();}}
}""",
            setup=setup_library,
        )

    def test_episode_spinner_paints_in_real_toolbar_and_after_restore(self):
        from PySide6.QtGui import QImage

        def delayed_setup(root):
            setup(root)
            (root / 'spaces/movies/backend.py').write_text(
                """import sys,time
sys.path.insert(0,%r)
from spaces.movies.backend import Backend
from spaces.movies.worker import serve
backend=Backend()
def handle(request):
 if request['op']=='episodes' and request.get('season') is not None:time.sleep(1.5)
 return backend.handle(request)
serve(handle,workers=8)
"""
                % str(support.DESKTOP)
            )

        with tempfile.TemporaryDirectory() as directory:
            pictures = [
                Path(directory) / name for name in ('loading.png', 'restored.png')
            ]
            self.run_qml(
                """import QtQuick
import QtTest
import Quickshell
import "ui"
ShellRoot {
 id:root
 InteractionState{id:interactions}
 SpaceHost{id:host;interactionState:interactions}
 TestCase{id:input;when:false;parent:host.contentItem}
 property int step:0
 property var retained:null
 property double started:0
 property bool capturing:false
 function check(v,m){if(!v)throw new Error(m);}
 function find(item,name,seen){
  if(!item)return null;seen=seen||new Set();if(seen.has(item))return null;seen.add(item);
  if(item.objectName===name)return item;
  for(const child of [...(item.children||[]),...(item.data||[])]){const found=find(child,name,seen);if(found)return found;}
  return null;
 }
 function spinnerCount(item){
  let count=item.visible&&item.running===true&&item.foreground!==undefined&&item.track!==undefined?1:0;
  for(const child of item.children??[])count+=spinnerCount(child);
  return count;
 }
 function capture(spinner,path){
  capturing=true;
  spinner.grabToImage(result=>{check(result.saveToFile(path),"could not capture spinner");capturing=false;step++;});
 }
 Timer{id:driver;interval:40;running:true;repeat:true;onTriggered:{driver.stop();try{
  if(capturing)return;
  if(step===0){SpaceState.open("series",Quickshell.screens[0]);step++;return;}
  const page=host.currentPage;if(!page)return;
  const activity=find(host.contentItem,"spaceActivityIndicator"),spinner=find(host.contentItem,"movieLoadingIndicator");
  if(step===1){
   if(page.busy)return;
   retained=page;page.tab="episodes";page.loadEpisodes(false);started=Date.now();step++;return;
  }
  if(step===2){
   if(Date.now()-started<150)return;
   check(page.episodeLoading&&spinner.visible&&spinner.running,"episode request has no spinner");
   check(spinner.width===28&&spinner.height===28,"toolbar ring has no size");
   check(spinnerCount(host.contentItem)===1,"episode request has duplicate or missing page spinners");
   check(activity.tooltipText==="Loading episodes…","tooltip does not describe current work");
   input.mouseMove(activity,14,14);capture(spinner,LOADING_IMAGE);return;
  }
  if(step===3){
   const tooltip=find(activity,"spaceActivityTooltip");if(!tooltip.visible)return;
   check(tooltip.text==="Loading episodes…","hover tooltip lost current request");
   SpaceState.hide();check(!spinner.visible&&!spinner.running&&!tooltip.visible&&!activity.tooltipText,"hidden page kept activity");
   SpaceState.open("series",Quickshell.screens[0]);started=Date.now();step++;return;
  }
  if(step===4){
   if(Date.now()-started<150)return;
   check(page===retained&&page.episodeLoading,"restore lost pending episode request");
   check(spinnerCount(host.contentItem)===1,"restore has duplicate or missing spinner");
   capture(spinner,RESTORED_IMAGE);return;
  }
  if(step===5){
   if(page.episodeLoading)return;
   check(page.episodes.length===1&&!spinner.visible&&!spinner.running&&!activity.tooltipText,"completed episode request kept activity");
   SpaceState.close("series");console.log("DISPLAY_PASS");Qt.quit();
  }
 }catch(error){console.error("DISPLAY_FAIL",step,error.message);Qt.quit();}finally{driver.restart();}}}
 Timer{interval:10000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout",step);Qt.quit();}}
}""".replace('LOADING_IMAGE', json.dumps(str(pictures[0]))).replace(
                    'RESTORED_IMAGE', json.dumps(str(pictures[1]))
                ),
                setup=delayed_setup,
            )
            for path in pictures:
                image = QImage(str(path))
                self.assertFalse(image.isNull(), path.name)
                red = sum(
                    image.pixelColor(x, y).alpha() > 128
                    and image.pixelColor(x, y).red() > 150
                    and image.pixelColor(x, y).green() < 80
                    and image.pixelColor(x, y).blue() < 80
                    for x in range(image.width())
                    for y in range(image.height())
                )
                self.assertGreater(
                    red, 30, f'{path.name}: visible/running spinner rendered blank'
                )

    def test_seasons_ratings_and_independent_hide_restore_close(self):
        self.run_qml(
            """import QtQuick
import QtQuick.Controls
import QtTest
import Quickshell
import "ui"
import "spaces/movies"
import "drawers"
ShellRoot {
 id:root
 InteractionState {id:interactions}
 SpaceHost {id:host;interactionState:interactions}
 TestCase {id:input;when:false;parent:host.contentItem}
 QtObject {id:session
  property var state:({capabilities:{},scheduledShutdown:""})
  property bool busy:false
  property string error:""
  property bool sleepPaused:false
  property bool lockingPaused:false
  property bool pausesAvailable:false
  function refresh(){}
 }
 FloatingWindow {id:drawerWindow;implicitWidth:480;implicitHeight:900;visible:true
  SpacesDrawer {id:drawer;anchors.fill:parent;active:drawerWindow.visible;screen:Quickshell.screens[0];service:session}
 }
 property int step:0
 property var seriesPage:null
 property var moviesPage:null
 function check(v,m){if(!v)throw new Error(m);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 function checkRatings(item){
  if(item.objectName.startsWith("rating:")){
   const row=item.contentItem;
   check(row.children[1].x-row.children[0].x-row.children[0].width===6,"rating icon/score gap stretched");
   check(item.width<105,"rating pair too wide: " + item.width + " content " + row.implicitWidth);
  }
  for(const child of item.children??[])checkRatings(child);
 }
 Timer {interval:60;running:true;repeat:true;onTriggered:{try{
  if(root.step===0){
   const entry=find(drawer,"space:series");input.mouseClick(entry,entry.width/2,entry.height/2);
   check(SpaceState.runningIds.includes("series"),"drawer cannot open series");drawerWindow.visible=false;root.step++;return;
  }
  const page=host.currentPage;
  if(!page||page.busy)return;
  if(root.step===1){
   root.seriesPage=page;check(page.kind==="tv"&&page.spaceId==="series","wrong kind/namespace");
   check(page.titles.length===1&&page.selected.title==="Fixture series","series catalogue missing");
   check(!page.gridMode,"initial layout differs from Movies");
   check(page.seasons.length===2,"seasons missing");
   checkRatings(page);
   const episodesTab=find(host.contentItem,"episodesTab");check(episodesTab.visible,"episodes tab hidden");
   input.mouseClick(episodesTab,episodesTab.width/2,episodesTab.height/2);root.step++;return;
  }
  if(root.step===2){
   check(page.episodes.length===1&&page.episodes[0].season==="1","first season missing");
   const row=find(page,"episodeRow");
   if(!row)return;
   check(find(row,"episodeRating").text==="8.3","episode score missing");
   row.optionsRequested();root.step=20;return;
  }
  if(root.step===20){
   const address=find(page.Overlay.overlay,"watchLinkAddress");
   if(!address)return;
   address.text="https://example.org/watch";
   find(page.Overlay.overlay,"saveWatchLink").clicked();root.step++;return;
  }
  if(root.step===21){
   if(!page.personal.watchLinks)return;
   check(page.linksFor(page.episodes[0])["https://example.org/watch"]==="example.org","episode link missing");
   check(!Object.keys(page.seriesLinks).length,"episode link leaked into Watch");
   const picker=find(page,"seasonPicker");picker.currentIndex=1;picker.activated(1);root.step=3;return;
  }
  if(root.step===3){
   check(page.episodes[0].season==="2","season switch missing");
   const toggle=find(host.contentItem,"catalogueLayoutToggle");input.mouseClick(toggle,toggle.width/2,toggle.height/2);page.save({favorite:true,bookmark:{season:2,number:1}});
   SpaceState.open("movies",Quickshell.screens[0]);root.step++;return;
  }
  if(root.step===4){
   root.moviesPage=page;check(page.kind==="movie"&&page.selected.title==="Fixture movie","Movies disturbed");
   check(!root.seriesPage.active&&SpaceState.runningIds.length===2,"switch disposed series");
   check(page.gridMode===false,"Series preferences leaked into Movies");
   SpaceState.open("series",Quickshell.screens[0]);root.step++;return;
  }
  if(root.step===5){
   check(page===root.seriesPage&&page.gridMode&&page.tab==="episodes"&&page.episodes[0].season==="2","restore lost Series state");
   page.searchOpen=true;host.escapeHandler();check(host.opened&&!page.searchOpen,"Escape priority broken");
   host.escapeHandler();check(!host.opened&&SpaceState.runningIds.length===2,"hide disposed instances");
   drawerWindow.visible=true;input.wait(30);
   const close=find(drawer,"closeSpace:series");check(close.visible,"Series close absent");
   input.mouseClick(close,close.width/2,close.height/2);
   check(SpaceState.runningIds.length===1&&!host.opened,"drawer close disturbed Movies or opened Series");drawerWindow.visible=false;
   SpaceState.open("movies",Quickshell.screens[0]);root.step++;return;
  }
  if(root.step===6){check(page===root.moviesPage,"close recreated Movies");SpaceState.open("series",Quickshell.screens[0]);root.step++;return;}
  if(root.step===7){
   check(page!==root.seriesPage&&page.personal.favorite,"fresh open lost Series favorite");
   check(page.season==="2"&&page.bookmark?.number===1,"bookmark did not restore season");
   check(page.gridMode,"Series preference not restored");
   check(page.tab==="overview","fresh open reused disposed navigation");
   SpaceState.close("movies");SpaceState.close("series");console.log("DISPLAY_PASS");Qt.quit();
  }
 }catch(e){console.error("DISPLAY_FAIL",e);Qt.quit();}}}
 Timer{interval:12000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout");Qt.quit();}}
}""",
            setup=setup,
        )

    def test_related_anime_switches_spaces_only_while_shown(self):
        def related_setup(root):
            setup(root)
            # Offline worker; the related lookup resolves late to the cached series.
            (root / 'spaces/movies/backend.py').write_text(
                """import sys,time,urllib.error,urllib.request
def offline(*args,**kwargs):raise urllib.error.URLError('offline fixture')
urllib.request.urlopen=offline
sys.path.insert(0,%r)
from spaces.movies.backend import Backend
from spaces.movies.worker import serve
backend=Backend()
def handle(request):
 if request['op']=='anime_entry':
  time.sleep(0.4)
  return dict(id='tt101',imdbId='tt101',kind='tv',title='Fixture series',year='2024')
 return backend.handle(request)
serve(handle)
"""
                % str(support.DESKTOP)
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
 property var movies:null
 function check(value,message){if(!value)throw new Error(message);}
 Timer{interval:50;running:true;repeat:true;onTriggered:{try{
  const screen=Quickshell.screens[0];
  if(step===0){SpaceState.open("movies",screen);step++;return;}
  if(step===1){
   const page=host.currentPage;if(!page||page.loading||page.titleLoading)return;
   movies=page;page.openRelated({malId:7});check(page.relatedLoading,"related lookup did not start");
   SpaceState.hide();step++;return;
  }
  if(step===2){
   if(movies.relatedLoading)return;
   check(!host.opened&&!interactions.activeSurface&&SpaceState.currentId==="movies"&&!SpaceState.runningIds.includes("series"),"hidden Movies switched or reopened Spaces");
   check(movies.detailError==="","abandoned lookup reported an unavailable module");
   SpaceState.open("movies",screen);movies.openRelated({malId:7});step++;return;
  }
  if(step===3){
   if(movies.relatedLoading)return;
   check(host.opened&&SpaceState.currentId==="series"&&!movies.active&&!movies.detailError,"shown Movies could not open the related series");
   step++;return;
  }
  if(step===4){
   if(host.currentPage?.selected.id!=="tt101")return;
   SpaceState.close("series");SpaceState.close("movies");console.log("DISPLAY_PASS");Qt.quit();
  }
 }catch(e){console.error("DISPLAY_FAIL",step,e);Qt.quit();}}}
 Timer{interval:12000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout",root.step);Qt.quit();}}
}""",
            setup=related_setup,
        )

    def test_specials_last_and_chosen_season_survives_refresh(self):
        self.run_qml(
            """import QtQuick
import Quickshell
import "ui"
ShellRoot {
 id:root
 InteractionState{id:interactions}
 SpaceHost{id:host;interactionState:interactions}
 property int step:0
 function check(value,message){if(!value)throw new Error(message);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 Timer{interval:50;running:true;repeat:true;onTriggered:{try{
  if(step===0){SpaceState.open("series",Quickshell.screens[0]);step++;return;}
  const page=host.currentPage;if(!page||page.busy)return;
  const picker=find(page,"seasonPicker"),seasons=JSON.stringify(page.seasons);
  const shown=page.episodes.map(row=>row.season+":"+row.title).join(",");
  if(step===1){
   check(seasons==='["1","2","0"]',"Specials are not last: "+seasons);
   check(page.season==="1"&&picker.displayText==="Season 1","default is not the first season: "+picker.displayText);
   check(picker.textAt(2)==="Specials","season 0 is not labelled Specials");
   page.tab="episodes";page.loadEpisodes(false);step++;return;
  }
  if(step===2){
   check(shown==="1:Season 1 premiere","first season not shown: "+shown);
   picker.currentIndex=1;picker.activated(1);step++;return;
  }
  if(step===3){
   check(page.season==="2"&&shown==="2:Season 2 premiere","chosen season not shown: "+shown);
   page.refreshTitle();step++;return;
  }
  if(step===4){
   check(seasons==='["1","2","3","0"]',"refresh did not reach the season list: "+seasons);
   check(page.season==="2"&&picker.currentIndex===1&&picker.displayText==="Season 2","refresh moved the chosen season: "+picker.displayText);
   check(shown==="2:Season 2 premiere refreshed","refresh did not reload the chosen season: "+shown);
   picker.currentIndex=3;picker.activated(3);step++;return;
  }
  if(step===5){
   check(page.season==="0"&&picker.displayText==="Specials"&&shown==="0:Special premiere","Specials not shown: "+shown);
   SpaceState.close("series");console.log("DISPLAY_PASS");Qt.quit();
  }
 }catch(e){console.error("DISPLAY_FAIL",step,e);Qt.quit();}}}
 Timer{interval:12000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout",root.step);Qt.quit();}}
}""",
            setup=specials_setup,
        )

    def test_library_episode_metadata_missing_media_and_watch_choice(self):
        self.run_qml(
            """import QtQuick
import Quickshell
import "ui"
ShellRoot {
 id:root
 InteractionState{id:interactions}
 SpaceHost{id:host;interactionState:interactions}
 property int step:0
 function check(value,message){if(!value)throw new Error(message);}
 function find(item,test){if(test(item))return item;for(const child of item.children??[]){const found=find(child,test);if(found)return found;}return null;}
 function named(name){return item=>item.objectName===name;}
 Timer{interval:40;running:true;repeat:true;onTriggered:{try{
  if(step===0){SpaceState.open("series",Quickshell.screens[0]);step++;return;}
  const page=host.currentPage;if(!page)return;
  if(step===1){
   // Episodes is open before either season source has answered.
   if(page.selected.id!=="tt101")return;
   check(page.localMode&&!page.seasons.length,"fixture did not start in Local before seasons");
   page.tab="episodes";step++;return;
  }
  if(page.busy)return;
  const picker=find(page,named("seasonPicker")),watch=find(page,named("onlineButton"));
  const row=find(page,item=>item.objectName==="episodeRow"&&item.episode.number===1);
  const shown=page.episodes.map(row=>row.season+":"+row.title).join(",");
  if(step===2){
   check(page.localFiles.length===3,"local files missing");
   check(JSON.stringify(page.seasons)==='["1","2","0"]'&&page.season==="1"&&picker.displayText==="Season 1","missing seasons were hidden: "+JSON.stringify(page.seasons));
   check(row&&row.findAvailable&&!row.localFile.path&&find(page,named("findSeason")).visible,"missing episode/season has no Find action");
   picker.currentIndex=1;picker.activated(1);step++;return;
  }
  if(step===3){
   if(!row)return;
   check(shown==="2:Catalogue one,2:Local two,2:Missing three,2:Local four"&&!page.detailError,"catalogue/local merge failed: "+shown+page.detailError);
   check(row.episode.plot==="Episode synopsis 1"&&row.episode.image.endsWith("/episode.png"),"owned episode lost its catalogue description or thumbnail");
   const image=find(row,item=>item.displayedSource!==undefined);
   if(!image?.hasImage)return;
   check(image.displayedSource.toString().endsWith("/episode.png"),"episode thumbnail did not render");
   const missing=find(page,item=>item.objectName==="episodeRow"&&item.episode.number===3);
   check(!row.findAvailable&&row.localFile.path&&missing?.findAvailable&&!missing.localFile.path&&!find(page,named("findSeason")).visible,"owned/missing Find actions disagree");
   page.applyLocalFiles(page.localFiles.filter(file=>file.episode!==2));
   check(page.episodes[0].plot==="Episode synopsis 1"&&page.episodes.some(episode=>episode.number===2),"inventory update discarded metadata or missing episode");
   const second=find(page,item=>item.objectName==="episodeRow"&&item.episode.number===2);
   if(second)check(second.findAvailable&&!second.localFile.path,"removed episode did not gain Find");
   page.tab="overview";watch.triggered(1);check(page.tab==="episodes","an episode provider did not open Episodes");
   step++;return;
  }
  if(step===4){
   // Delegates return with the Episodes tab; click the local first episode.
   if(!row)return;
   row.clicked();step++;return;
  }
  if(step===5){
   check(!page.bookmark,"failed playback saved a bookmark");
   check(page.detailError==="fixture online=True provider=0 episode=1","online choice played the local copy: "+page.detailError);
   page.tab="overview";watch.triggered(2);step++;return;
  }
  if(step===6){
   check(page.tab==="overview","a provider without episode URLs opened Episodes");
   check(page.detailError==="fixture online=True provider=1 episode=None","series page not requested: "+page.detailError);
   watch.triggered(0);check(page.tab==="episodes","Local did not open Episodes");
   step++;return;
  }
  if(step===7){
   if(!row)return;
   row.clicked();step++;return;
  }
  if(step===8){
   // The request names the provider the button shows, not an earlier choice.
   check(page.detailError==="fixture online=False provider=0 episode=1","Local choice did not prefer the file: "+page.detailError);
   page.loadEpisodes(false,true);step++;return;
  }
  if(step===9){
   check(page.detailError==="fixture episode metadata unavailable"&&page.episodes[0].plot==="Episode synopsis 1"&&page.episodes[3].title==="Local four","offline refresh discarded metadata or local-only episodes");
   page.play(page.episodes[3],false);step++;return;
  }
  if(step===10){
   if(!page.bookmark)return;
   check(page.bookmark.number===4&&watch.text==="Continue S02E04","local episode was not bookmarked");
   page.save({bookmark:null});step++;return;
  }
  if(step===11){
   if(page.bookmark)return;
   check(watch.text==="Watch","clearing did not reset Continue");
   SpaceState.close("series");console.log("DISPLAY_PASS");Qt.quit();
  }
 }catch(e){console.error("DISPLAY_FAIL",step,e);Qt.quit();}}}
 Timer{interval:12000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout",root.step);Qt.quit();}}
}""",
            setup=local_setup,
        )
