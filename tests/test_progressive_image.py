"""Artwork previews upgrade to originals and share downloads with the backdrop."""

import unittest
import support


def setup(root):
    for name, size, color in [('low', 120, 'red'), ('full', 2400, 'green')]:
        (root / (name + '.svg')).write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d"><rect width="100%%" height="100%%" fill="%s"/></svg>'
            % (size, size // 2, color)
        )
    (root / 'spaces/movies/image_cache.py').write_text(
        """import sys,time,json,threading
from pathlib import Path
sys.path.insert(0,%r)
from spaces.movies.worker import serve
counts={}
lock=threading.Lock()
def handle(r):
 key='full' if r['url'].endswith('/full') else 'low'
 with lock:
  counts[key]=counts.get(key,0)+1
  Path(%r).write_text(json.dumps(counts))
 time.sleep(.75 if key=='full' else .03)
 return (Path(%r)/(key+'.svg')).as_uri()
serve(handle)
"""
        % (str(support.DESKTOP), str(root / 'counts.json'), str(root))
    )


@unittest.skipUnless(support.QS, 'Quickshell is required')
class ProgressiveImageTests(unittest.TestCase):
    run_qml = support.run_qml

    def test_failed_image_retries_without_animating_empty_buffers(self):
        self.run_qml(
            """import QtQuick
import Quickshell
import "spaces/movies"
FloatingWindow {
 id:window
 implicitWidth:200;implicitHeight:200;visible:true
 property int attempts:0
 function acquire(){}
 function release(){}
 function fetch(url,callback){
  const ticket={callback};
  attempts++;
  Qt.callLater(()=>{
   if(!ticket.callback)return;
   if(attempts===1)ticket.callback("", "unavailable");
   else ticket.callback(Qt.resolvedUrl("icons/film.svg"), "");
  });
  return ticket;
 }
 CrossfadeImage {
  id:image; anchors.fill:parent; cacheService:window; source:"https://fixture.invalid/test"
  onTransitioningChanged: if(transitioning){
   console.error("DISPLAY_FAIL","animated empty buffers");Qt.quit();
  }
  onHasImageChanged: if(hasImage && window.attempts===2){console.log("DISPLAY_PASS");Qt.quit();}
 }
 Timer{interval:5000;running:true;onTriggered:{console.error("DISPLAY_FAIL retry timeout");Qt.quit();}}
}""",
        )

    def test_fast_scroll_skips_cold_urls_and_cancels_queued_cards(self):
        def fixture(root):
            (root / 'spaces/movies/image_cache.py').write_text(
                """import sys,json
from pathlib import Path
requests=[]
for line in sys.stdin:
 r=json.loads(line)
 requests.append(r['url'].split('/')[-1])
 Path(%r).write_text(','.join(requests))
 print(json.dumps(dict(id=r['id'],result=%r)),flush=True)
"""
                % (str(root / 'requests'), (root / 'icons/film.svg').as_uri())
            )

        self.run_qml(
            """import QtQuick
import Quickshell
import Quickshell.Io
import "spaces/movies"
ShellRoot {
 id:root
 property int step:0
 property int received:0
 readonly property string base:"https://fixture.invalid/"
 ArtworkCache {id:cache}
 FileView {id:requests;path:Quickshell.shellPath("requests");blockLoading:true;printErrors:false}
 FloatingWindow {
  implicitWidth:200;implicitHeight:200;visible:true
  CachedImage {id:row;cacheService:cache;deferLoad:true;remoteSource:root.base+"skipped"}
  CachedImage {id:other;cacheService:cache}
 }
 function check(v,m){if(!v)throw new Error(m);}
 Timer {interval:25;running:true;repeat:true;onTriggered:{try{
  if(!root.step){
   check(row.deferred && !cache.pending.size && !cache.queued.size,"cold image fetched during scroll");
   for(let i=0;i<4;i++)cache.fetch(root.base+i,()=>root.received++);
   other.remoteSource=root.base+"abandoned";
   row.remoteSource=root.base+"shared";
   row.deferLoad=false;
   cache.dispatch();
   check(cache.pending.size===4 && cache.queued.size===2,"worker backlog was not bounded");
   other.deferLoad=true;
   check(cache.queued.size===1,"offscreen image still queued");
   other.remoteSource=row.remoteSource;
   other.deferLoad=false;
   check(cache.queued.size===1,"duplicate URL queued");
   root.step++;return;
  }
  if(root.received!==4||row.loadStatus!==Image.Ready||other.loadStatus!==Image.Ready)return;
  if(root.step===1){
   row.deferLoad=true;
   row.remoteSource=root.base+"0";
   check(!row.deferred,"warm URL deferred");
   root.step++;return;
  }
  requests.reload();
  check(requests.text()==="0,1,2,3,shared","unexpected fetches "+requests.text());
  console.log("DISPLAY_PASS");Qt.quit();
 }catch(e){console.error("DISPLAY_FAIL",e);Qt.quit();}}}
 Timer{interval:5000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout");Qt.quit();}}
}""",
            setup=fixture,
        )

    def test_backdrop_blends_on_top_in_both_directions(self):
        self.run_qml(
            """import QtQuick
import Quickshell
import "spaces/movies"
FloatingWindow {
 id:window
 implicitWidth:200;implicitHeight:200;visible:true
 property int step:0
 CrossfadeImage {
  id:image;anchors.fill:parent;fadeInOnTop:true;duration:220
  source:Qt.resolvedUrl("low.svg")
 }
 Timer {interval:20;running:true;repeat:true;onTriggered:{try{
  if(!image.hasImage || image.loading)return;
  if(window.step%2===0){
   if(image.transitioning)return;
   if(window.step===4){console.log("DISPLAY_PASS");Qt.quit();return;}
   image.source=Qt.resolvedUrl(window.step===0?"full.svg":"low.svg");
   window.step++;return;
  }
  const next=image.incoming;
  if(!image.transitioning||!next||next.opacity<=0||next.opacity>=1)return;
  const previous=image.children.find(item=>item.objectName===(image.frontIsA?"imageA":"imageB"));
  if(previous.opacity!==1||next.z<=previous.z)throw Error("dark or obscured transition");
  window.step++;
 }catch(e){console.error("DISPLAY_FAIL",e);Qt.quit();}}}
 Timer{interval:5000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout",window.step);Qt.quit();}}
}""",
            setup=setup,
        )

    def test_preview_is_replaced_by_original_and_downloads_are_shared(self):
        self.run_qml(
            """import QtQuick
import Quickshell
import Quickshell.Io
import "spaces/movies"
ShellRoot {
 id:root
 property int step:0
 ArtworkCache{id:cache;spaceId:"pictures"}
 FloatingWindow{id:window;implicitWidth:800;implicitHeight:600;visible:true
  MovieBackdrop{id:backdrop;anchors.fill:parent;cacheService:cache;ownerKey:"first";source:"https://fixture.invalid/full";poster:"https://fixture.invalid/low"}
  ProgressiveImage{id:preview;width:620;height:310;cacheService:cache;ownerKey:"first";fillMode:Image.PreserveAspectFit;source:"https://fixture.invalid/full";previewSource:"https://fixture.invalid/low"}
 }
 FileView{id:counts;path:Qt.resolvedUrl("counts.json").toString().replace("file://","");blockLoading:true;printErrors:false}
 function check(v,m){if(!v)throw new Error(m);}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 Timer{interval:25;running:true;repeat:true;onTriggered:{try{
  if(root.step===0){if(!preview.usingPreview)return;check(preview.displayedSource.toString().endsWith('/low'),"low-quality image was not shown first");root.step++;return;}
  if(preview.loading || preview.transitioning || backdrop.loading)return;
  check(preview.hasImage && !preview.usingPreview && preview.displayedSource.toString().endsWith('/full'),"detail remained on thumbnail");
  const full=find(preview,"progressiveFullImage");
  const decoded=find(full,full.frontIsA?"imageA":"imageB");
  check(decoded.sourceSize.width>=620,"original was decoded below display resolution");
  check(!backdrop.usingPoster,"backdrop remained on preview");
  counts.reload();const requests=JSON.parse(counts.text());
  check(requests.full===1 && requests.low===1,"detail and backdrop downloaded the same source twice");
  console.log("DISPLAY_PASS");Qt.quit();
 }catch(e){console.error("DISPLAY_FAIL",e);Qt.quit();}}}
 Timer{interval:8000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout");Qt.quit();}}
}""",
            setup=setup,
        )
