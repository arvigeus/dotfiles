"""Public audio metadata, shared checkpoints and Music player handoff."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import support

sys.path.insert(0, str(support.DESKTOP))
from spaces.books import releases
from spaces.music import listening as audio, backend


class ListeningTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(audio, 'ROOT', Path(tmp)))
        self.enterContext(
            patch.object(audio, 'cache', return_value=audio.JsonCache('listening', tmp))
        )
        self.book = dict(id='audiobooks:book', source='audiobooks', title='Volume One')
        self.addCleanup(audio.close)
        self.files = dict(
            result=[
                dict(name='track10.mp3', track='10', length='1:02:03'),
                dict(name='track2_64kb.mp3', original='track2.mp3', track='2'),
                dict(name='track2.mp3', source='original', title='Two', track='2'),
                dict(name='private.mp3', private='true'),
                dict(name='../outside.mp3'),
            ]
        )

    def test_archive_tracks_and_shared_progress(self):
        with patch.object(releases, 'request', return_value=self.files):
            tracks = audio.recordings(self.book)
            self.assertEqual(
                [r['id'] for r in tracks],
                ['audiobooks:book:track2.mp3', 'audiobooks:book:track10.mp3'],
            )
            self.assertEqual(tracks[1]['duration'], 3723)
            backend.dispatch(dict(op='checkpoint', track=tracks[1], seconds=97.5))
            audio.close()
            rows = audio.browse(dict(source='audiobooks', item=self.book))['songs']
            self.assertEqual(rows[1]['resume'], 97.5)
            self.assertEqual(audio.annotate([self.book])[0]['resume'], 97.5)
            with (
                patch.object(backend.shutil, 'which', return_value='mpv'),
                patch.object(backend, 'STREAMS') as streams,
                patch.object(backend, 'player_socket', return_value='socket'),
            ):
                streams.provider_url.return_value = 'http://localhost/fixture'
                command = backend.start_player(dict(track=rows[1]))['command']
                self.assertIn('--start=97.500', command)
            audio.checkpoint(tracks[0], 25)
            self.assertEqual(audio.position(tracks[1]), 0)
            audio.checkpoint(tracks[0], 25, True)
            self.assertEqual(audio.position(tracks[0]), 0)
            self.assertEqual(
                (audio.ROOT / 'listening.sqlite').stat().st_mode & 0o777, 0o600
            )

    def test_podcast_progress_is_per_episode_and_favorites_survive_reopen(self):
        show = dict(id='podcasts:73', source='podcasts', kind='album', title='News')
        first = dict(
            trackId=1,
            episodeContentType='audio',
            episodeUrl='https://example.org/audio',
            trackTimeMillis=42000,
        )
        data = [
            first,
            first | dict(trackId=2),
            first | dict(trackId=3, episodeContentType='video'),
            first | dict(trackId=4, episodeUrl='file:///tmp/x'),
        ]
        with patch.object(audio, 'apple', return_value=data):
            episodes = audio.recordings(show)
        self.assertEqual(len(episodes), 2)
        self.assertEqual(episodes[0]['duration'], 42)
        for i, episode in enumerate(episodes):
            audio.checkpoint(episode, 10 + i)
        audio.favorite(show, True)
        audio.favorite(episodes[0], True)
        result = audio.browse(dict(source='podcasts', favorites=True))
        self.assertEqual([r['resume'] for r in result['items']], [10, 11])
        audio.favorite(show, False)
        self.assertEqual(
            len(audio.browse(dict(source='podcasts', favorites=True))['items']), 1
        )

    def test_store_chart_and_archive_only_filter(self):
        entry = {
            'im:name': {'label': 'A Tale'},
            'id': {
                'label': 'https://books.apple.com/fiction',
                'attributes': {'im:id': '55'},
            },
        }
        with patch.object(
            releases, 'request', return_value=dict(feed=dict(entry=[entry]))
        ):
            store = audio.books('', {}, 0, ('', ''))['items'][0]
            self.assertEqual(store['id'], 'appleaudio:55')
            self.assertTrue(releases.serial(store))
        data = dict(
            response=dict(
                numFound=111,
                docs=[dict(identifier='example', title='Fixture', creator=['Author'])],
            )
        )
        with patch.object(releases, 'request', return_value=data) as fetch:
            page = audio.books(
                'fixture', dict(scans=True, language='eng'), 40, ('1990', '')
            )
            query = fetch.call_args.args[1]
            self.assertIn('collection:librivoxaudio', query['q'])
            self.assertIn('year:[1990 TO *]', query['q'])
            self.assertEqual(page['next'], '80')
            self.assertEqual(page['items'][0]['id'], 'audiobooks:example')
            concert = audio.archive('concerts', 'venue song', 0, {}, ('', ''))
            self.assertIn('collection:etree', fetch.call_args.args[1]['q'])
            self.assertIn('description:"song"', fetch.call_args.args[1]['q'])
            self.assertEqual(concert['items'][0]['id'], 'concerts:example')


@unittest.skipUnless(support.QS, 'Quickshell required')
class ListeningSpaceTests(unittest.TestCase):
    run_qml = support.run_qml

    def test_public_sources_and_audiobook_handoff(self):
        from test_music_space import setup

        def fixture(root):
            setup(root)
            path = root / 'spaces/music/backend.py'
            code = path.read_text()
            code = code.replace(
                '    if op == "lyrics":',
                """    if op == "listening":
        source=args["source"]
        if args.get("item"):
            return dict(songs=[dict(id=source+(":book:"+str(i)+".mp3" if source=="audiobooks" else ":"+str(i)),kind="song",collection=args["item"]["id"],source=source,title="Track "+str(i),resume=i*5,updated=i) for i in (1,2)])
        return dict(items=[dict(source=source,id=source+":55",kind="album",title="Release")])
    if op == "lyrics":""",
            )
            path.write_text(code)
            books = root / 'spaces/books/backend.py'
            replace = """    BooksBackend.browse = lambda self, request: dict(items=[dict(id='audiobooks:book',title='Book',source='audiobooks')],next='')
    releases.request = lambda *args: dict(result=[dict(name='1.mp3'),dict(name='2.mp3')])
    backend = BooksBackend()
"""
            books.write_text(
                books.read_text().replace('    backend = BooksBackend()\n', replace)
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
 function find(item,name){if(item.objectName===name)return item;for(const child of item.children??[]){const found=find(child,name);if(found)return found;}return null;}
 function check(v,m){if(!v)throw new Error(m);}
 Timer {interval:80;running:true;repeat:true;onTriggered:{try{
  if(!step){SpaceState.open("music",Quickshell.screens[0]);step++;return;}
  const page=host.currentPage;if(!page?.initialized||page.loading)return;
  const choice=find(page.toolbarTarget,"musicBrowseSource"),player=find(page,"musicPlayback");
  if(step===1){page.changeSection("discover");choice.activated(1);step++;return;}
  if(step===2){
   check(choice.visible&&page.rows[0]?.source==="podcasts","podcast browse "+page.error);
   page.select(page.rows[0]);step++;return;
  }
  if(step===3){
   check(page.entityReady&&page.rows.length===2,"episodes "+page.error);
   page.select(page.rows[0]);step++;return;
  }
  if(step===4){
   if(player.preparing)return;
   check(player.longForm&&player.queueSongs.length===1,"single episode");
   player.shuffleEnabled=true;player.repeatAllEnabled=true;
   choice.activated(2);step++;return;
  }
  if(step===5){
   check(page.rows[0]?.source==="concerts","concert browse");
   page.select(page.rows[0]);step++;return;
  }
  if(step===6){
   page.playCollection(null);
   check(player.currentTrackIndex===1&&!player.useShuffle&&!player.useRepeat,"concert resume");
   SpaceState.open("books",Quickshell.screens[0]);step=60;return;
  }
  if(step===60){
   if(!page.selected?.id)return;
   check(find(page,"listenButton").visible&&find(page,"releasesTab").text==="Chapters","book actions");
   find(page,"releasesTab").clicked();step++;return;
  }
  if(step===61){
   const list=find(page,"releaseList");if(!list?.currentItem)return;
   list.currentItem.clicked();step=7;return;
  }
  if(step===62){
   const list=find(page,"releaseList");if(page.busy||!list?.count)return;
   check(list.model[0].source==="Resume at 0:42","Books lost progress "+list.model[0].source);
   SpaceState.close("books");SpaceState.close("music");console.log("DISPLAY_PASS");Qt.quit();return;
  }
  if(step===7){
   if(player.currentTrack?.id!=="audiobooks:book:1.mp3"||!player.playerProcess)return;
   check(player.queueSongs.length===2&&page.entity.title==="Book","chapter queue");
   player.seekTo(42);step++;return;
  }
  if(!page.progress["audiobooks:book:1.mp3"])return;
  check(page.progress["audiobooks:book:1.mp3"].seconds===42,"seek checkpoint");
  player.playNext(true);
  check(player.currentTrackIndex===1&&!player.canGoNext(),"sequential chapters");
  player.stopPlayback();
  check(player.useShuffle&&player.useRepeat,"song preferences changed");
  SpaceState.open("books",Quickshell.screens[0]);step=62;
 }catch(e){console.error("DISPLAY_FAIL",step,String(e),e.stack);Qt.quit();}}}
 Timer {interval:9500;running:true;onTriggered:{console.error("DISPLAY_FAIL timeout",step,host.currentPage?.error);Qt.quit();}}
}""",
            setup=fixture,
        )
