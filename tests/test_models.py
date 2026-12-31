"""Plain snapshots must refresh reordered rows without losing their delegates."""

import unittest

import support


@unittest.skipUnless(support.QS, 'Quickshell is required')
class ModelTests(unittest.TestCase):
    def test_card_reserves_room_for_labels_and_preserves_video_aspect(self):
        support.run_qml(
            self,
            """import QtQuick
import Quickshell
import "spaces/movies"
FloatingWindow {
 id:window
 implicitWidth:400;implicitHeight:400;visible:true
 property int acquisitions:0
 function acquire(){acquisitions++;}
 function release(){}
 ArtworkCard {
  id:card;objectName:"sample";width:300;height:330;cacheService:window
  text:"A long title that wraps across two lines"
 }
 Timer {interval:80;running:true;onTriggered:{try{
  const frame=card.contentItem.children.find(item=>item.objectName==="sampleImageFrame");
  const initial=frame.height;
  card.subtitle="Artist";
  if(!(frame.height>0 && frame.height<initial))throw Error("subtitle overlaps image");
  card.subtitle="";
  if(frame.height!==initial)throw Error("subtitle left a gap");
  card.imageAspectRatio=16/9;
  card.subtitle="Channel";
  card.width=320;
  if(Math.abs(frame.width/frame.height-16/9)>0.001)throw Error("video thumbnail distorted");
  if(window.acquisitions)throw Error("empty card acquired image buffers");
  card.imageSource=Qt.resolvedUrl("icons/film.svg");
  const count=window.acquisitions;
  card.imageSource="";
  card.imageSource=Qt.resolvedUrl("icons/book-open.svg");
  if(!count || window.acquisitions!==count)throw Error("image buffers were not reused");
  console.log("DISPLAY_PASS");Qt.quit();
 }catch(error){console.error("DISPLAY_FAIL",error);Qt.quit();}}}
}""",
        )

    def test_buffered_grid_only_requests_visible_cold_artwork(self):
        support.run_qml(
            self,
            """import QtQuick
import Quickshell
import "spaces/movies"
FloatingWindow {
 id:window
 implicitWidth:200;implicitHeight:300;visible:true
 property var tickets:[]
 property int step:0
 function acquire(){}
 function release(){}
 function isWarm(url){return url.endsWith("/16");}
 function fetch(url,callback){
  const ticket={url,callback};tickets.push(ticket);return ticket;
 }
 GridView {
  id:grid;anchors.fill:parent;model:100;cacheBuffer:600;reuseItems:true;currentIndex:-1
  cellWidth:200;cellHeight:150
  delegate:ArtworkCard {
   required property int index
   width:200;height:150;cacheService:window
   deferArtwork:window.step===2
   imageSource:"https://fixture.invalid/"+index
  }
 }
 Timer {interval:50;running:true;repeat:true;onTriggered:{
  if(!window.step&&!grid.itemAtIndex(4))return;
  const live=window.tickets.filter(t=>t.callback).map(t=>t.url.split("/").pop()).sort().join(",");
  const expected=["0,1","6,7","16","16,17",""][window.step];
  if(live!==expected){console.error("DISPLAY_FAIL","expected",expected,"got",live);Qt.quit();return;}
  if(!window.step)grid.contentY=900;
  else if(window.step===3)grid.visible=false;
  else if(window.step===4){console.log("DISPLAY_PASS");Qt.quit();return;}
  window.step++;
  if(window.step===2)grid.contentY=2400;
 }}
 Timer {interval:4000;running:true;onTriggered:{console.error("DISPLAY_FAIL","no buffered cards");Qt.quit();}}
}""",
        )

    def test_recycled_artwork_cards_release_the_old_image_request(self):
        support.run_qml(
            self,
            """import QtQuick
import Quickshell
import "spaces/movies"
FloatingWindow {
 id:window
 implicitWidth:220;implicitHeight:300
 property var tickets:[]
 property int reused:0
 function acquire(){}
 function release(){}
 function fetch(url,callback,refresh){
  const ticket={url,callback};tickets.push(ticket);return ticket;
 }
 ListView {
  id:list;anchors.fill:parent;model:100;cacheBuffer:0;reuseItems:true;currentIndex:-1
  delegate:ArtworkCard {
   required property int index
   width:200;height:150;cacheService:window
   imageSource:index<10?"https://fixture.invalid/"+index:""
   ListView.onReused:window.reused++
  }
 }
 Timer {interval:80;running:true;repeat:true;onTriggered:{
  if(!window.tickets.length)return;
  if(!window.reused){list.contentY+=300;return;}
  if(list.contentY<2400){list.contentY+=300;return;}
  if(window.tickets.some(t=>t.callback))console.error("DISPLAY_FAIL","pooled card retained artwork");
  else console.log("DISPLAY_PASS");
  Qt.quit();
 }}
 Timer {interval:4000;running:true;onTriggered:{console.error("DISPLAY_FAIL","cards not reused");Qt.quit();}}
}""",
        )

    def test_catalogue_mixed_reorder_removals_payload_and_append(self):
        support.run_qml(
            self,
            """import QtQuick
import Quickshell
import "spaces/movies/Catalogue.js" as Catalogue
ShellRoot {
 ListModel { id: model; property int batches: 0; onRowsInserted: batches++ }
 property var current: []
 function check(keys, expected, append=false) {
  const items = keys.map((id, index) => ({id, index}));
  current = Catalogue.update(model, current, items, append);
  if (current.map(row => row.id).join("") !== expected || model.count !== expected.length)
   throw Error("wrong snapshot: " + JSON.stringify(current));
  for (let i=0; i<model.count; ++i) {
   const row = model.get(i);
   if (row.key !== expected[i] || row.payload !== JSON.stringify(current[i]))
    throw Error("stale row " + i);
  }
 }
 Timer { interval:1;running:true;onTriggered:{try{
  check(["a","b","c","d","e","f","g","h"], "abcdefgh");
  if (model.batches !== 1) throw Error("initial rows were not batched");
  check(["x","g","c","y","b","c",""], "xgcyb");
  check(["g","z","x","w"], "xgcybzw", true);
  check(["w","z","b","y","c","g","x"], "wzbycgx");
  check([], "");
  console.log("DISPLAY_PASS");Qt.quit();
 }catch(e){console.error("DISPLAY_FAIL",e);Qt.quit();}}}
}""",
        )

    def test_update_and_reorder_preserve_delegate_and_current_record(self):
        support.run_qml(
            self,
            """import QtQuick
import Quickshell
import "ui"
ShellRoot {
 property var rows: [{key:"a",value:1},{key:"b",value:2}]
 property var first: null
 property var second: null
 property int stage: 0
 FloatingWindow {
  visible: true
  Repeater {
   id: items
   model: KeyedModel { values: rows }
   delegate: Item { required property var modelData; property int value: modelData.value }
  }
 }
 Timer { interval: 100; running: true; repeat: true; onTriggered: {
  try {
   if(stage===0) {
    first=items.itemAt(0); second=items.itemAt(1);
    rows=[{key:"a",value:3},{key:"b",value:4}];
   } else if(stage===1) {
    if(items.itemAt(0)!==first || first.value!==3 || second.value!==4) throw Error("update lost state");
    rows=[{key:"b",value:5},{key:"a",value:6}];
   } else {
    if(items.itemAt(0)!==second || items.itemAt(1)!==first || second.value!==5 || first.value!==6)
     throw Error("reordered records are stale or delegates were replaced");
    console.log("DISPLAY_PASS"); Qt.quit();
   }
   stage++;
  } catch(e) { console.error("DISPLAY_FAIL",e); Qt.quit(); }
 }}
}""",
        )

    def test_unchanged_snapshots_keep_bindings_and_focus(self):
        support.run_qml(
            self,
            """import QtQuick
import QtQuick.Controls
import Quickshell
import "ui"
import "ui/Models.js" as Models
ShellRoot {
 property int changes: 0
 property int evaluations: 0
 function rows(order, value) {
  // Python snapshots can enumerate keys in any order; nested values are lists.
  const all = {a: {key: "a", value: value, routes: [{name: "x"}]}, b: {routes: [{name: "y"}], value: 2, key: "b"}};
  return order.map(key => all[key]);
 }
 FloatingWindow {
  id: window
  visible: true
  Column {
   Repeater {
    id: items
    model: KeyedModel { id: keyed; values: rows(["a", "b"], 1) }
    delegate: TextField {
     required property var modelData
     text: modelData.key ?? ""
     onModelDataChanged: evaluations++
    }
   }
  }
 }
 Connections { target: keyed; function onDataChanged() { changes++; } }
 ListModel { id: plain; dynamicRoles: true }
 function check(value, message) { if (!value) throw new Error(message); }
 Timer { interval: 100; running: true; onTriggered: {
  try {
   const first = items.itemAt(0);
   first.forceActiveFocus();
   // Ignore notifications emitted while the initial rows were inserted.
   changes = 0;
   const before = evaluations;
   keyed.values = rows(["a", "b"], 1);
   keyed.values = rows(["a", "b"], 1).map(row => {
    const reversed = {};
    for (const key of Object.keys(row).reverse()) reversed[key] = row[key];
    return reversed;
   });
   check(changes === 0 && evaluations === before, "unchanged records were rewritten");
   keyed.values = rows(["b", "a"], 1);
   check(changes === 0 && items.itemAt(1) === first && first.activeFocus, "a move rewrote records or lost focus");
   keyed.values = rows(["b", "a"], 3);
   check(changes === 1 && first.modelData.value === 3 && first.activeFocus, "a changed record lost focus or stayed stale");
   // Duplicate or missing keys still mirror the snapshot row for row.
   keyed.values = [{key: "d", value: 1}, {key: "d", value: 2}, {value: 3}, {value: 4}];
   keyed.values = [{key: "d", value: 5}, {value: 6}];
   check(keyed.count === 2 && items.count === 2 && items.itemAt(0).modelData.value === 5
    && items.itemAt(1).modelData.value === 6, "stale rows remained: " + keyed.count);
   Models.sync(plain, [{name: "x"}, {name: "x"}], "name");
   Models.sync(plain, [], "name");
   check(plain.count === 0, "emptied snapshot left rows");
   console.log("DISPLAY_PASS"); Qt.quit();
  } catch(e) { console.error("DISPLAY_FAIL", e); Qt.quit(); }
 }}
}""",
        )
