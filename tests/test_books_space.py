"""Books uses production workers, controls and the retained fullscreen host."""

import json
import sys
import unittest

import support
from test_movies_space import setup as movies_setup

sys.path.insert(0, str(support.DESKTOP))
from spaces.books.backend import BooksBackend


def setup(root):
    movies_setup(root)
    # qBittorrent/scan stub: one unidentified file, never a real Documents folder.
    (root / 'spaces/movies/torrent_backend.py').write_text("""import json,sys,time
for line in sys.stdin:
 r=json.loads(line);op=r['op']
 if op=='scan':
  assert not r.get('path') and r.get('kind')=='book',r
  time.sleep(.15)
  result=dict(imported=[],review=[dict(token='unknown',path='/Books/Unknown.epub',guess=dict(title='Unknown'),reason='Choose the matching catalogue title.')],limited=False)
 else:result=[]
 print(json.dumps(dict(id=r['id'],result=result)),flush=True)
""")
    backend = BooksBackend(
        root / 'config/quickshell/desktop/spaces/books/books.json',
        root / 'data/quickshell/desktop/spaces/books',
        root / 'cache/quickshell/desktop/spaces/books',
    )
    book = dict(
        id='OL100W',
        title='Fixture book',
        authors=[dict(id='OL1A', name='Fixture author')],
        firstPublishYear=2024,
        editionCount=2,
        languages=['eng'],
        subjects=['Computing'],
        description='A saved synopsis',
        ratingAverage=4.2,
        ratingCount=12,
        coverSmall='',
        coverLarge='',
    )
    artwork = root / 'book-art.svg'
    artwork.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="300" height="450"><rect width="300" height="450" fill="#315a68"/><text x="35" y="130" fill="white" font-size="30">Fixture book</text></svg>'
    )
    book['coverSmall'] = artwork.as_uri()
    book['coverLarge'] = artwork.as_uri()
    backend.put_cache('work:OL100W', book)
    backend._save_favorite(book, True)
    backend.put_cache(
        'author:OL1A',
        dict(id='OL1A', name='Fixture author', biography='A saved biography'),
    )
    backend.close()
    path = root / 'spaces/books/backend.py'
    source = path.read_text()
    # Use the real request/response path and database without contacting any provider.
    fixture = """    original_browse = BooksBackend.browse
    BooksBackend.browse = lambda self, request: original_browse(self, dict(request, favorites=True))
    BooksBackend.author_details = lambda self, request: dict(id="OL1A",name="Fixture author",biography="A saved biography")
    BooksBackend.author_works = lambda self, request: dict(items=self.browse({})["items"],next="")
    BooksBackend.editions = lambda self, request: dict(items=[dict(id="OL100M", title="Fixture edition", isbn=["9780306406157"], languages=["eng"])],next="")
    def delayed_download(self, request):
        os.environ["XDG_DOCUMENTS_DIR"] = str(self.data / "test-documents")
        def action():
            for _ in range(8):
                check_cancelled(); time.sleep(0.1)
            with self.staging_directory() as directory:
                source = directory / "fixture.epub"
                source.write_bytes(b"fixture book")
                book = request["book"]
                title = dict(book,kind="book",author="Fixture author",year=2024)
                return dict(path=self.local.add(title,source))
        return self.downloads.start("Fixture download", action)
    BooksBackend.queue_provider_download = delayed_download
"""
    path.write_text(
        source.replace(
            '    backend = BooksBackend()\n', fixture + '    backend = BooksBackend()\n'
        )
    )


def setup_invalid_providers(root):
    setup(root)
    config = root / 'config/quickshell/desktop/spaces/books/providers.json'
    config.parent.mkdir(parents=True, exist_ok=True)
    config.touch(mode=0o600)
    provider = dict(id='invalid ID')
    config.write_text(json.dumps(dict(providers=[provider, provider])))


@unittest.skipUnless(support.QS, 'Quickshell is required')
class BooksSpaceTests(unittest.TestCase):
    run_qml = support.run_qml

    def test_local_search_reuses_initial_list_until_refresh(self):
        def local_setup(root):
            movies_setup(root)
            (root / 'spaces/books/backend.py').write_text("""import json,sys
reads=0
for line in sys.stdin:
 r=json.loads(line);op=r['op'];result={}
 if op=='local_list':
  reads+=1
  result=[dict(id=str(i),title='Book '+str(i),authors=[dict(name=name)],reads=reads) for i,name in enumerate(['Austen','Hugo'])]
 elif op=='details':result=r['book']
 elif op=='local_files':result=[]
 print(json.dumps(dict(id=r['id'],result=result)),flush=True)
""")

        self.run_qml(
            """import QtQuick
import Quickshell
import "spaces/books" as Books
FloatingWindow {
 implicitWidth:1440;implicitHeight:900
 Books.Main {id:page;active:true;anchors.fill:parent}
 property int stage:0
 function find(item){if(item.objectName==="bookSearch")return item;for(const child of item.children??[]){const found=find(child);if(found)return found;}return null;}
 Timer {interval:50;running:true;repeat:true;onTriggered:{try{
  if(page.loading||page.books.length!==(stage===1?1:2))return;
  if(page.books[0].reads!==(stage===3?2:1))throw Error("unexpected library read count");
  if(stage===0){page.searchOpen=true;find(page).text="hugo";stage++;}
  else if(stage===1){
   if(page.selected.id!=="1")throw Error("wrong author selected");
   page.updateBook(Object.assign({},page.selected,{description:"Fresh detail"}));
   find(page).clear();stage++;
  }else if(stage===2){
   if(page.selected.id!=="1")throw Error("lost selection");
   if(page.books[1].description!=="Fresh detail")throw Error("stale detail after clearing search");
   page.refreshLocalLibrary();stage++;
  }else{
   page.active=false;if(page.localBooks)throw Error("hidden snapshot retained");
   console.log("DISPLAY_PASS");Qt.quit();
  }
 }catch(e){console.error("DISPLAY_FAIL",e);Qt.quit();}}}
 Timer {interval:5000;running:true;onTriggered:{console.error("DISPLAY_FAIL",stage,page.error);Qt.quit();}}
}""",
            setup=local_setup,
        )

    def test_layout_details_escape_retention_jobs_and_independent_close(self):
        self.run_qml(
            """import QtQuick
import QtQuick.Controls
import QtTest
import Quickshell
import "ui"
ShellRoot {
 id:root
 InteractionState {id:interactions}
 SpaceHost {id:host;interactionState:interactions}
 TestCase {id:input;when:false;parent:host.contentItem}
 property int step:0
 property var retained:null
 property int notifications:0
 function check(value,message){if(!value)throw new Error(message);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 function click(item){input.mouseClick(item,item.width/2,item.height/2);}
 Timer {id:driver;interval:80;running:true;repeat:false;onTriggered:{try{
  if(root.step===0){SpaceState.open("books",Quickshell.screens[0]);root.step++;return;}
  const page=host.currentPage;if(!page||page.loading||page.detailLoading)return;
  if(root.step===1){
   page.deliverNotification=()=>notifications++;
   check(page.books.length===1&&page.selected.title==="Fixture book","saved catalogue missing");
   check(page.personal.favorite,"favorite missing");
   check(!find(page,"bookCover"),"overview repeats the catalogue cover");
   const background=find(host.contentItem,"booksBackground");
   check(background&&background.color.toString()==="#000000","Books background is not black");
   check(!find(host.contentItem,"booksBackdrop"),"Books still loads a backdrop");
   const synopsis=find(page,"bookDescription");
   check(synopsis.visible&&synopsis.width>300,"synopsis does not share the detail column");
   const toolbar=find(host.contentItem,"booksToolbar");const hide=find(host.contentItem,"hideSpace");
   check(toolbar.parent===page.toolbarTarget&&toolbar.visible,"toolbar missing from common host");
   const libraryTab=find(toolbar,"booksLibraryTab"),browseTab=find(toolbar,"booksBrowseTab");
   check(browseTab.x-libraryTab.x-libraryTab.width<24,"Books tabs spread across the toolbar");
   const bell=find(host.contentItem,"booksActivityButton"),layout=find(host.contentItem,"layoutButton");
   check(bell.iconName==="bell"&&bell.text==="Notifications"&&bell.width===layout.width&&bell.width===42,"Books notification button size or label differs");
   const activity=Array.from(page.data).find(item=>item.objectName==="booksNotifications");
   const worker=Array.from(page.data).find(item=>item.objectName==="booksService");
   worker.jobStartFailed("Fixture transfer failed");
   check(activity.visible&&activity.shownJobs.some(job=>job.error==="Fixture transfer failed")&&!page.findOffersError&&notifications===1,"transfer start failure was not reported as a notification");
   activity.dismissFinished();activity.close();
   const findBooks=find(page,"booksFind");
   findBooks.jobs=[{id:"fixture-torrent",title:"Fixture book",status:"review",active:false,message:"Review files"}];
   check(activity.shownJobs.some(job=>job.torrentJob?.id==="fixture-torrent"),"torrent missing from Books notifications");
   activity.actionRequested(activity.shownJobs.find(job=>job.torrentJob));
   check(page.tab==="torrent"&&findBooks.reviewJobId==="fixture-torrent","torrent review notification did not open Find");
   findBooks.reviewJobId="";findBooks.jobs=[];page.tab="overview";
   check(Math.abs(toolbar.mapToItem(host.contentItem,0,0).y+toolbar.height/2-hide.mapToItem(host.contentItem,0,0).y-hide.height/2)<1,"toolbar not beside hide");
   const rail=find(page,"catalogueRail");const grid=find(page,"catalogueGrid");
   check(rail.visible&&!grid.visible&&rail.height>200,"rail geometry wrong");
   click(find(host.contentItem,"layoutButton"));input.wait(40);
   check(grid.visible&&Math.abs(grid.width/page.width-0.51)<0.01,"grid proportions wrong");
   const saved=page.books.slice();
   page.updateCatalogue(Array.from({length:28},(_,i)=>Object.assign({},saved[0],{id:"OL"+(100+i)+"W"})),false);
   for(const width of [709.92,1250.01,1294.38,1290.3]) {
    grid.width=width;grid.forceLayout();input.wait(20);
    const columns=Math.max(2,Math.floor(width/155));
    const last=grid.itemAtIndex(columns-1),next=grid.itemAtIndex(columns);
    check(last&&next&&last.y===0&&next.y>0,"grid dropped its last column at "+width);
    check(width-(last.x+last.width)<columns+9,"blank column remains beside detail at "+width);
   }
   grid.width=Qt.binding(()=>page.width*0.51);page.updateCatalogue(saved,false);
   const spinner=find(host.contentItem,"booksLoadingIndicator");
   for(const flag of ["detailLoading","offersLoading","providerResolving","findOffersLoading","authorLoading","editionsLoading"]) {
    page.tab=flag==="authorLoading"?"author":flag==="editionsLoading"?"editions":"overview";
    page[flag]=true;check(page.busy&&spinner.running&&spinner.visible,"toolbar spinner ignored "+flag);page[flag]=false;
   }
   page.tab="overview";
   check(!find(page,"booksFind").showLoading,"Find still has nested spinners");
   page.searchOpen=true;const search=find(host.contentItem,"bookSearch");search.text="fixture";
   page.links=[{name:"Fixture"}];
   const fields=find(toolbar,"bookSearchBy");
   check(fields.visible&&fields.text==="All","wrong book search field");
   fields.clicked();check(fields.popup.visible,"search menu missing");
   host.escapeHandler();check(search.text==="fixture","site menu Escape cleared search");
   host.escapeHandler();check(host.opened&&search.text===""&&page.searchOpen,"search clear priority wrong");
   host.escapeHandler();check(host.opened&&!page.searchOpen,"search close priority wrong");
   Theme.setMode("light");input.wait(40);
   check(find(page,"bookDescription").color.toString()==="#ffffff","light desktop broke the immersive reading palette");
   page.filtersOpen=true;host.escapeHandler();check(host.opened&&!page.filtersOpen,"filters Escape hid Books");
   click(find(page,"editionsTab"));root.step++;return;
  }
  if(root.step===2){
   if(page.editionsLoading||!page.editions.length)return;
   check(page.tab==="editions"&&find(page,"editionList").count===1,"editions missing");
   host.escapeHandler();check(host.opened&&page.tab==="overview","edition Escape hid Books");
   page.showAuthor(page.selected.authors[0]);root.step++;return;
  }
  if(root.step===3){
   if(page.authorLoading||!page.authorWorks.length)return;
   check(page.authorDetails.biography==="A saved biography","author missing");
   host.escapeHandler();check(page.tab==="overview"&&host.opened,"author Escape hid Books");
   click(find(host.contentItem,"booksLibraryTab"));root.step=20;return;
  }
  if(root.step===20){
   check(page.localMode&&!page.scanOpen,"library tab opened the review");
   click(find(host.contentItem,"booksRefreshButton"));
   check(page.localScan.scanning&&!page.scanOpen,"Refresh did not scan directly");
   root.step=22;return;
  }
  if(root.step===22){
   if(page.localScan.scanning||!page.scanOpen)return;
   check(page.localScan.review.length===1&&!page.localScan.showScanControls,"review has scan path controls");
   check(find(page,"catalogueGrid").visible&&page.tab==="overview","review replaced the catalogue");
   host.escapeHandler();check(host.opened&&!page.scanOpen,"review Escape hid Books");
   // A review that finishes after leaving My Library waits until returning.
   click(find(host.contentItem,"booksRefreshButton"));click(find(host.contentItem,"booksBrowseTab"));
   root.step=23;return;
  }
  if(root.step===23){
   if(page.localScan.scanning)return;
   check(!page.scanOpen&&page.reviewPending,"review opened outside My Library");
   click(find(host.contentItem,"booksLibraryTab"));
   check(page.scanOpen&&!page.reviewPending,"deferred review lost");
   click(find(host.contentItem,"booksBrowseTab"));check(!page.scanOpen,"review stayed over Browse");
   root.step=21;return;
  }
  if(root.step===21){
   page.downloadOffer({title:"Fixture download"});root.retained=page;
   host.dismiss();check(SpaceState.runningIds.includes("books")&&!page.active,"hide destroyed Books");
   check(!find(host.contentItem,"booksLoadingIndicator").running,"hidden toolbar spinner kept running");
   root.step=4;return;
  }
  if(root.step===4){
   const service=Array.from(root.retained.data).find(item=>item.objectName==="booksService");
   if(!service.jobs.some(job=>job.state==="finished"))return;
   check(notifications===2,"hidden Books completion notification missing or duplicated");
   check(SpaceState.open("books",Quickshell.screens[0])&&host.currentPage===root.retained,"restore recreated Books");
   check(host.currentPage.gridMode,"layout lost on restore");
   SpaceState.open("movies",Quickshell.screens[0]);root.step++;return;
  }
  if(root.step===5){
   if(SpaceState.currentId!=="movies")return;
   check(root.retained.localFiles.length===1,"hidden download was not refreshed on restore");
   const movies=host.currentPage;
   SpaceState.close("books");input.wait(40);
   check(host.opened&&host.currentPage===movies&&SpaceState.runningIds.includes("movies")&&!SpaceState.runningIds.includes("books"),"Books close disturbed Movies");
   SpaceState.open("books",Quickshell.screens[0]);root.step++;return;
  }
  if(root.step===6){
   check(host.currentPage!==root.retained&&page.gridMode,"fresh instance or layout restore failed");
   SpaceState.close("movies");
   const hide=find(host.contentItem,"hideSpace");click(hide);
   check(!host.opened&&SpaceState.runningIds.includes("books"),"X did not hide Books");
   SpaceState.close("books");console.log("DISPLAY_PASS");Qt.quit();
  }
 }catch(error){console.error("DISPLAY_FAIL",error.message+" "+error.stack);Qt.quit();}finally{driver.restart();}}}
 Timer {interval:11000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout at "+root.step);Qt.quit();}}
}
""",
            setup=setup,
        )

    def test_serial_release_list_and_filter(self):
        def serial_setup(root):
            setup(root)
            path = root / 'spaces/books/backend.py'
            fixture = """    def lookup(url, params):
        if '/metadata/' in url:
            return dict(files=[dict(name='Test 1_jp2.zip'),dict(name='Test 3_jp2.zip')])
        return dict(response=dict(numFound=0,docs=[]))
    releases.request = lookup
    BooksBackend.browse = lambda self,request:dict(items=[dict(title='Test',id='comics:test',source='comics',scanId='test')],next='')
"""
            path.write_text(
                path.read_text().replace(
                    '    backend = BooksBackend()\n',
                    fixture + '    backend = BooksBackend()\n',
                )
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
 function check(value,message){if(!value)throw new Error(message);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 Timer {interval:80;running:true;repeat:true;onTriggered:{try{
  if(!host.currentPage){SpaceState.open("books",Quickshell.screens[0]);return;}
  const page=host.currentPage;if(page.busy||!page.active||!page.selected.id)return;
  if(step===0){
    const source=find(page.toolbarTarget,"bookSource");
    source.activated(4);check(page.catalogueFilters.shelf==="periodicals","periodicals");
    source.activated(3);check(page.catalogueFilters.shelf==="comics","comics");step++;return;
  }
  if(step===1){
    check(!find(page,"openLibraryButton")&&find(page,"readOnlineButton").options[0]==="Read scan"&&find(page,"favoriteButton").visible,"serial actions");
    const tab=find(page,"releasesTab");check(tab.visible,"missing releases");tab.clicked();step++;return;
  }
  const list=find(page,"releaseList");
  if(step===2){
    if(!list?.count)return;
    check(list.visible&&list.count===3&&!list.model[1].url&&list.model[2].label==="Issue 3","release rows");
    find(page,"releaseFilter").text="Issue 3";step++;return;
  }
  check(list.count===1,"filter failed");
  host.escapeHandler();check(page.tab==="releases"&&list.count===3,"filter escape");
  host.escapeHandler();check(page.tab==="overview","release escape");
  SpaceState.close("books");console.log("DISPLAY_PASS");Qt.quit();
 }catch(error){console.error("DISPLAY_FAIL",error.message+" "+error.stack);Qt.quit();}}}
 Timer {interval:9000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout",root.step);Qt.quit();}}
}""",
            setup=serial_setup,
        )

    def test_catalogue_search_fields_and_filters(self):
        self.run_qml(
            """import QtQuick
import Quickshell
import "ui"
ShellRoot {
 id:root
 InteractionState {id:interactions}
 SpaceHost {id:host;interactionState:interactions}
 function check(value,message){if(!value)throw new Error(message);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 Timer {interval:80;running:true;repeat:true;onTriggered:{try{
  if(!host.currentPage){SpaceState.open("books",Quickshell.screens[0]);return;}
  const page=host.currentPage;if(page.loading||!page.active)return;
  const toolbar=page.toolbarTarget;
  const source=find(toolbar,"bookSource"),fields=find(toolbar,"bookSearchBy"),filters=find(toolbar,"filtersButton");
  check(source.currentText==="Books"&&source.count===5,"missing catalogues");
  page.searchOpen=true;page.links=[{name:"Fixture"}];
  const search=find(toolbar,"bookSearch");search.text="fixture";
  filters.clicked();
  const panel=find(toolbar,"inlineFilters"),language=find(panel,"bookLanguage"),genre=find(panel,"bookGenre");
  check(panel.visible&&find(panel,"bookSource")===source,"catalogue selector is outside the top-bar filter");
  check(language.visible&&!genre.visible,"book controls missing from top bar");
  language.text="eng";find(panel,"applyBookFilters").clicked();
  check(panel.visible&&page.filters.language==="eng","applying filters collapsed the top bar");
  check(fields.popup.itemAt(6).text==="Search on another site"&&fields.popup.itemAt(7).text==="Fixture","site group order");
  fields.popup.itemAt(5).triggered();check(page.searchBy==="isbn","ISBN field");
  source.activated(2);
  check(fields.text==="Title"&&search.text==="fixture"&&!page.filters.language,"manga switch");
  check(fields.popup.itemAt(2).text==="Characters"&&fields.popup.itemAt(3).text==="Staff","manga fields");
  check(panel.visible&&!language.visible&&genre.visible,"manga controls missing from top bar");
  host.escapeHandler();fields.popup.itemAt(2).triggered();
  check(page.searchBy==="characters"&&!filters.visible,"character search leaked title controls");
  source.activated(1);
  check(page.shelf==="audiobooks"&&!page.archive&&fields.text==="All"&&filters.visible,"audiobook filters");
  const archive=find(toolbar,"bookArchiveOnly");
  archive.checked=true;archive.clicked();
  check(page.catalogueFilters.scans&&page.shelf==="audiobooks","archive filters");
  source.activated(0);
  check(!page.catalogueFilters.scans&&page.filters.language==="eng","lost Books filters");
  SpaceState.close("books");console.log("DISPLAY_PASS");Qt.quit();
 }catch(error){console.error("DISPLAY_FAIL",error.message+" "+error.stack);Qt.quit();}}}
 Timer {interval:9000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout");Qt.quit();}}
}
""",
            setup=setup,
        )

    def test_setup_errors_refresh_scope_and_subject_filters(self):
        self.run_qml(
            """import QtQuick
import QtQuick.Controls
import QtTest
import Quickshell
import "ui"
ShellRoot {
 id:root
 InteractionState {id:interactions}
 SpaceHost {id:host;interactionState:interactions}
 TestCase {id:input;when:false;parent:host.contentItem}
 property int step:0
 function check(value,message){if(!value)throw new Error(message);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 Timer {id:driver;interval:80;running:true;repeat:false;onTriggered:{try{
  if(root.step===0){SpaceState.open("books",Quickshell.screens[0]);root.step++;return;}
  const page=host.currentPage;if(!page||page.loading||page.detailLoading||!page.selected.id)return;
  if(root.step===1){
   if(!page.setupError)return;
   // The catalogue loaded after init failed; its success must not hide the problem.
   check(page.error===""&&page.setupError.includes("unique"),"provider setup error lost: "+page.setupError);
   const message=find(page,"booksError");
   check(message.visible&&message.text===page.setupError,"provider setup error not shown");
   check(!page.providerNames.length&&find(page,"readOnlineButton").options.length===1,"invalid providers still offered");
   const book=page.selected;
   page.clearSelection();page.selectBook(Object.assign({},book,{favorite:false}));
   check(!page.personal.favorite,"fixture selection already favorite");
   page.refreshBook();root.step++;return;
  }
  if(root.step===2){
   // Refresh replaces metadata only; the selection's favorite reply still applies.
   if(!page.personal.favorite)return;
   check(page.selected.description==="A saved synopsis"&&!("warning" in page.selected),"refreshed details wrong");
   check(find(page,"favoriteButton").highlighted&&find(page,"favoriteButton").iconName==="star-filled","Books favorite state is inconsistent");
   check(page.favorites===false&&!page.localMode,"fixture starts outside Browse");
   page.favorites=true;page.browse(false,false);root.step++;return;
  }
  if(root.step===3){
   const subject=find(page,"bookSubject");
   check(subject&&subject.visible,"subject filter missing");
   input.mouseClick(subject,subject.width/2,subject.height/2);
   check(!page.favorites&&!page.localMode&&page.filters.subject==="Computing","subject filter stayed in Favorites");
   check(!page.filtersOpen&&find(page.toolbarTarget,"filtersButton").highlighted,"active Books filter is not indicated");
   SpaceState.close("books");console.log("DISPLAY_PASS");Qt.quit();
  }
 }catch(error){console.error("DISPLAY_FAIL",error.message+" "+error.stack);Qt.quit();}finally{driver.restart();}}}
 Timer {interval:11000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout at "+root.step);Qt.quit();}}
}
""",
            setup=setup_invalid_providers,
        )
