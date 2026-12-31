import json
import shutil
from unittest.mock import patch
import tempfile
import unittest
import wave
from pathlib import Path
from urllib.parse import urlparse

import support
from test_radio_space import setup
from spaces.radio import ambient
from spaces.radio.backend import RadioBackend


class AmbientTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg required')
    def test_loops(self):
        with tempfile.TemporaryDirectory() as tmp:
            backend = RadioBackend(tmp, tmp, tmp)
            for index in range(10):
                request = dict(op='ambient-loop', index=index)
                path = Path(urlparse(backend.handle(request)['url']).path)
                stamp = path.stat().st_mtime_ns
                with wave.open(str(path)) as wav:
                    self.assertEqual(wav.getnframes(), 24 * 24000)
                    self.assertTrue(any(wav.readframes(24000)))
                backend.handle(request)
                self.assertEqual(stamp, path.stat().st_mtime_ns)

    def test_recordings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            url = 'https://upload.wikimedia.org/wikipedia/commons/a/ab/Field.ogg'
            info = dict(
                url=url,
                duration=45,
                size=800,
                extmetadata=dict(
                    Artist=dict(value='<b>Artist</b>'),
                    LicenseShortName=dict(value='CC BY 4.0'),
                ),
            )
            response = dict(
                query=dict(
                    pages=dict(
                        a=dict(title='File:Field.ogg', pageid=12, imageinfo=[info])
                    )
                )
            )
            with patch.object(ambient, 'fetch', return_value=json.dumps(response)):
                (clip,) = ambient.search(root, dict(query='forest'))['items']
            self.assertEqual(clip['artist'], 'Artist')
            with (
                patch.object(
                    ambient,
                    'fetch',
                    side_effect=[
                        json.dumps(dict(error=dict(code='search-error'))),
                        json.dumps(response),
                    ],
                ),
                patch.object(ambient.time, 'sleep'),
            ):
                self.assertEqual(
                    ambient.search(root, dict(query='birds'))['items'], [clip]
                )
            backend = RadioBackend(tmp, tmp, tmp)
            self.assertFalse(backend.handle(dict(op='ambient-list'))['freesound'])
            backend.handle(
                dict(op='ambient-pin', clip=dict(clip, level=20), pinned=True)
            )
            self.assertEqual(
                RadioBackend(tmp, tmp, tmp).handle(dict(op='ambient-list'))['pins'],
                [clip],
            )
            self.assertEqual(
                backend.handle(dict(op='ambient-pin', clip=clip, pinned=False))['pins'],
                [],
            )

            mix = dict(
                name='Field', levels=[0] * 10 + [12], online=[dict(clip, level=42)]
            )
            self.assertEqual(ambient.mixes(root, mix)['items'], [mix])
            for change in [
                dict(url='file:///private'),
                dict(duration=300),
                dict(license='Unknown'),
                dict(level=110),
            ]:
                with self.assertRaises(ValueError):
                    ambient.mixes(
                        root, dict(mix, online=[dict(clip, level=12) | change])
                    )
            self.assertEqual(ambient.mixes(root)['items'], [mix])
            (root / 'freesound-token').write_text('example')
            self.assertTrue(backend.handle(dict(op='ambient-list'))['freesound'])
            sample = ambient.CAFE
            response = dict(
                results=[
                    dict(
                        sample,
                        username=sample['artist'],
                        previews={'preview-hq-mp3': sample['url']},
                    )
                ]
            )
            with patch.object(ambient, 'fetch', return_value=json.dumps(response)):
                self.assertEqual(
                    ambient.search(root, dict(query='cafe', source='freesound'))[
                        'items'
                    ],
                    [sample],
                )

    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg required')
    def test_clip_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wav = Path(urlparse(ambient.loop(root, 0)['url']).path).read_bytes()
            with patch.object(ambient, 'fetch', return_value=wav) as fetch:
                result = ambient.recorded_loop(root, ambient.CAFE)
                self.assertEqual(ambient.recorded_loop(root, ambient.CAFE), result)
                fetch.assert_called_once()
                with self.assertRaises(ValueError):
                    ambient.recorded_loop(root, dict(ambient.CAFE, id=1))
                fetch.assert_called_once()

    @unittest.skipUnless(support.QS, 'Quickshell required')
    def test_mixer(self):
        def prepare(root):
            setup(root)
            path = root / 'spaces/radio/ambient.py'
            with path.open('a') as f:
                f.write("""
def search(config, request):
    return dict(items=[dict(CAFE, id=i, name=request['query'], source=request['source'],url='https://upload.wikimedia.org/wikipedia/commons/a/ab/Field.ogg') for i in (42,43)])

def recorded_loop(cache, raw):
    return loop(cache,raw['id']-42)
""")

        support.run_qml(
            self,
            """import QtQuick
import Quickshell
import "ui"
ShellRoot {
 InteractionState {id:interactions}
 SpaceHost {id:host;interactionState:interactions}
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const result=find(child,name);if(result)return result;}return null;}
 Timer {interval:100;running:true;repeat:true;property int step:0;onTriggered:{
   if(!step){SpaceState.open("radio",Quickshell.screens[0]);step++;return;}
   const page=host.currentPage;
   if(!page?.initialized)return;
   if(step===1){find(host.contentItem,"radioAmbientButton").clicked();step++;return;}
   const mixer=find(page,"ambientMixer");
   if(!mixer||!mixer.visible)return;
   const toolbar=find(host.contentItem,"radioToolbar"),name=find(toolbar,"ambientName"),save=find(toolbar,"ambientSave");
   if(step===2){
     if(name.visible)console.error("DISPLAY_FAIL name visible before save");
     mixer.levels=[50,20,0,0,0,0,0,0,0,0];
     save.clicked();
     if(!name.visible)console.error("DISPLAY_FAIL no name editor");
     name.text="Rain";save.clicked();step++;return;
   }
   const query=find(toolbar,"ambientQuery"),results=find(page,"ambientResults");
   if(step===4){
     const add=find(results,"ambientAdd:0");
     if(!add)return;
     if(!results.visible||mixer.results[0].name!=="forest"||find(page,"ambientLayer0").visible)console.error("DISPLAY_FAIL inline results");
     const first=find(results,"ambientPreview:0"),second=find(results,"ambientPreview:1");
     if(!second)return;
     if(first.x>=add.x)console.error("DISPLAY_FAIL preview order");
     first.clicked();
     if(mixer.previewIndex!==0||mixer.total!==70||mixer.online.length)console.error("DISPLAY_FAIL preview changed mix");
     second.clicked();
     if(mixer.previewIndex!==1)console.error("DISPLAY_FAIL switch preview");
     second.clicked();
     if(mixer.previewIndex!==-1)console.error("DISPLAY_FAIL stop preview");
     first.clicked();
     add.clicked();
     if(mixer.previewIndex!==-1)console.error("DISPLAY_FAIL preview after adding");
     step++;return;
   }
   if(step===5){
     if(mixer.pinBusy)return;
     if(query.visible||results.visible||mixer.total!==120||!find(page,"ambientLayer0").visible)console.error("DISPLAY_FAIL restore layers");
     if(find(page,"ambientRemove:0").visible||!find(page,"ambientRemove:10").visible)console.error("DISPLAY_FAIL remove slot");
     mixer.selectMix(-1);
     if(mixer.online.length!==1||mixer.total!==0)console.error("DISPLAY_FAIL recording retention",mixer.error);
     find(page,"ambientRemove:10").clicked();step++;return;
   }
   if(step===6){
     if(mixer.pinBusy)return;
     if(mixer.online.length)console.error("DISPLAY_FAIL remove");
     mixer.changeRecording(mixer.cafe,true);step++;return;
   }
   if(step===7){
     if(mixer.pinBusy)return;
     mixer.selectMix(-1);
     if(mixer.online[0]?.name!=="Café"||mixer.total!==0)console.error("DISPLAY_FAIL personal Café");
     find(page,"ambientRemove:10").clicked();step++;return;
   }
   if(step===8){
     if(mixer.pinBusy)return;
     if(mixer.online.length||find(page,"ambientLayer10"))console.error("DISPLAY_FAIL remove Café");
     mixer.saved=[{name:"Legacy",levels:[0,0,0,0,0,0,0,0,0,0,29],online:[]}];
     mixer.selectMix(0);mixer.running=false;
     if(mixer.online[0]?.name!=="Café"||mixer.total!==29)console.error("DISPLAY_FAIL legacy Café");
     find(host.contentItem,"radioStationHeading").clicked();
     if(mixer.visible)console.error("DISPLAY_FAIL still visible");
     SpaceState.close("radio");console.log("DISPLAY_PASS");Qt.quit();return;
   }
   if(!mixer.saved.length)return;
   if(mixer.total!==70||mixer.saved[0].levels[1]!==20)console.error("DISPLAY_FAIL incorrect levels");
   if(!mixer.cafe||find(page,"ambientLayer10"))console.error("DISPLAY_FAIL unexpected default Café");
   const rain=find(page,"ambientLayer0");
   mixer.online=[Object.assign({},mixer.cafe,{level:22})];
   if(!find(page,"ambientLayer10")||mixer.total!==92)console.error("DISPLAY_FAIL online card");
   mixer.adjust(10,31);
   if(mixer.total!==101||rain!==find(page,"ambientLayer0"))console.error("DISPLAY_FAIL layer update");
   mixer.online=[];
   if(name.visible||!find(toolbar,"ambientSaved").visible)console.error("DISPLAY_FAIL saved mix selector");
   save.clicked();
   name.text="Discard me";
   find(toolbar,"ambientClear").clicked();
   if(name.visible||mixer.selectedName!=="Rain"||mixer.total!==70)console.error("DISPLAY_FAIL cancel changed mix");
   find(toolbar,"ambientSearch").clicked();
   if(!query.visible||find(toolbar,"ambientProvider").visible)console.error("DISPLAY_FAIL search did not open");
   query.text="rain";
   query.clear();
   if(results.visible||!find(page,"ambientLayer0").visible)console.error("DISPLAY_FAIL clear search");
   query.text="forest";step++;
 }}
 Timer {interval:6000;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout");Qt.quit();}}
}""",
            setup=prepare,
        )
