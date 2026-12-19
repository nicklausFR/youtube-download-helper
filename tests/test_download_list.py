"""Exercise the list through the real Qt controller without contacting YouTube."""

import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QDragEnterEvent, QDropEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QHeaderView, QLineEdit, QMessageBox, QPushButton
from test_features import DATA, m, request_tab_preview, restore_checkpoint, save_checkpoint
from test_thumbnails import image_bytes
from qt_download_list import AUDIO, DEFAULT_FORMATS, ROLE, SELECTION, SUBTITLES, VIDEO
from qt_window import application
from taskbar_drop import TaskbarDrop, nearby_button


FIRST = 'https://youtu.be/current1234'
SECOND = 'https://youtu.be/queued12345'
THIRD = 'https://youtu.be/unplanned12'
FOURTH = 'https://youtu.be/fourth12345'


class DownloadList(unittest.TestCase):
    def setUp(self):
        self.output = tempfile.TemporaryDirectory(prefix='yd-list-tests-')
        self.addCleanup(self.output.cleanup)
        with patch.object(m.YoutubeDownloaderApp, '_read_format_defaults', return_value=DEFAULT_FORMATS.copy()):
            self.a = m.YoutubeDownloaderApp(list_view=True)
        self.a.ytdlp = 'yt-dlp.exe'
        self.a.ffmpeg = 'ffmpeg.exe'
        self.tree = self.a.download_table.tree
        self.table = self.a.download_table
        self.rows = self.a.download_table.rows
        self.download = self.mock(self.a.orchestrator, 'download', return_value=MagicMock())
        self.mock(self.a, '_schedule_queue_analysis')
        self.mock(self.a, '_request_download_folder', return_value=self.output.name)
        self.mock(m.messagebox, 'showerror')
        self.a.show()
        application().processEvents()

    def tearDown(self):
        self.a.dispose()
        application().processEvents()

    def mock(self, target, method, **kwargs):
        patcher = patch.object(target, method, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def prepare(self, url, fixture=DATA):
        self.a._url_link_submitted(url)
        if self.a.analysis_job is not None:
            self.a.after_cancel(self.a.analysis_job)
            self.a.analysis_job = None
        data = copy.deepcopy(fixture)
        data.update(id=url.rsplit('/', 1)[-1], title=f'Vidéo {len(self.rows)}')
        self.a.tab_analysis_data[(url, self.a.access_var.get())] = data
        self.tree.setCurrentItem(self.rows[url])
        self.a._show_queue_tab(url)
        application().processEvents()

    def event(self, *event):
        self.a.events.put(event)
        self.a._poll_events()
        application().processEvents()
        application().processEvents()

    def reanalyze(self, url):
        menu = self.table.line_menu(self.rows[url])
        action = next(action for action in menu.actions() if action.text() == 'Relancer l’analyse')
        self.assertTrue(action.isEnabled())
        with patch.object(m.DownloadOrchestrator, 'analyze', return_value=MagicMock()) as analyze:
            action.trigger()
        self.assertEqual(analyze.call_args.args[0], url)
        other_menu = self.table.line_menu(self.rows[url])
        self.assertFalse(next(action for action in other_menu.actions()
                              if action.text() == 'Relancer l’analyse').isEnabled())
        return self.a.queue_analysis_orchestrator.engine

    def analysis_result(self, engine, kind, value):
        engine.events.put((kind, engine.analysis_token, value))
        self.a._poll_queue_analysis_events()
        application().processEvents()

    def open_streams(self, url, column):
        self.table.stream_popup.close()
        index = self.tree.indexFromItem(self.rows[url], column)
        self.tree.scrollTo(index)
        rect = self.tree.visualRect(index)
        QTest.mouseClick(self.tree.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
        self.assertTrue(self.table.stream_popup.isVisible())
        self.assertEqual(self.table.stream_url, url)
        group = self.table.stream_tree.topLevelItem(0)
        return {group.data(0, ROLE): group, **self.items(group)}

    def items(self, parent):
        items = {}
        for index in range(parent.childCount()):
            child = parent.child(index)
            if key := child.data(0, ROLE):
                items[key] = child
            items.update(self.items(child))
        return items

    def test_column_stream_choices_change_the_real_request(self):
        self.prepare(FIRST)
        for column, kind, current, desired in ((VIDEO, 'video', '720', '1080'),
                                               (AUDIO, 'audio', 'source129', 'dub128'),
                                               (SUBTITLES, 'subtitle', None, 'fr')):
            children = self.open_streams(FIRST, column)
            self.assertEqual(children['group', kind].checkState(0),
                             Qt.CheckState.Checked if current else Qt.CheckState.Unchecked)
            if current:
                self.assertEqual(children[kind, current].checkState(0), Qt.CheckState.Checked)
            self.assertTrue(children[kind, desired].flags() & Qt.ItemFlag.ItemIsUserCheckable)
            self.assertTrue(self.table.stream_tree.visualItemRect(children[kind, desired]).isValid())
            children[kind, desired].setCheckState(0, Qt.CheckState.Checked)
        self.table.stream_popup.close()
        menu = self.table.line_menu(self.rows[FIRST])
        self.assertEqual(menu.actions()[0].text(), 'Télécharger')
        menu.actions()[0].trigger()
        request = self.download.call_args.args[0]
        self.assertEqual(request.format_id, '1080+source129+dub128')
        self.assertEqual(request.subtitle_languages, 'fr')
        self.assertEqual(request.container, 'mkv')
        children = self.open_streams(FIRST, VIDEO)
        self.assertNotIn(Qt.ItemFlag.ItemIsUserCheckable, children['video', '1080'].flags())

    def test_estimated_size_is_visible_after_background_analysis_and_stays_with_the_row(self):
        self.prepare(FIRST)
        self.assertEqual(self.rows[FIRST].text(2), '≈ 600 o')
        self.a.download_defaults = dict(container='MKV', video='1080', audio='fr', subtitles=['fr'])
        self.a._url_link_submitted(SECOND)
        self.assertEqual(self.rows[SECOND].text(2), '—')
        with patch.object(m.DownloadOrchestrator, 'analyze', return_value=MagicMock()):
            m.YoutubeDownloaderApp._schedule_queue_analysis(self.a, SECOND)
        engine = self.a.queue_analysis_orchestrator.engine
        self.analysis_result(engine, 'analysis_ok', dict(DATA, id='queued12345', title='Vidéo suivante'))
        self.assertEqual(self.table.selected_url(), FIRST)
        self.assertIn('1080p', self.rows[SECOND].text(VIDEO))
        self.assertEqual(self.rows[SECOND].text(2), '≈ 1.1 Ko + sous-titres')

        self.tree.setCurrentItem(self.rows[SECOND])
        self.assertEqual(self.rows[FIRST].text(2), '≈ 600 o')
        self.assertEqual(self.rows[SECOND].text(2), '≈ 1.1 Ko + sous-titres')
        children = self.open_streams(SECOND, VIDEO)
        children['video', '720'].setCheckState(0, Qt.CheckState.Checked)
        self.table.stream_popup.close()
        self.assertEqual(self.rows[SECOND].text(2), '≈ 599 o + sous-titres')
        self.tree.setCurrentItem(self.rows[FIRST])
        self.assertEqual(self.rows[SECOND].text(2), '≈ 599 o + sous-titres')

    def test_completed_row_survives_queue_advancement_and_restart(self):
        self.prepare(FIRST, dict(DATA, description='Présentation complète\n\nChapitres et détails.'))
        self.a._start_download()
        self.prepare(SECOND)
        self.a._start_download()
        self.prepare(THIRD)
        item = self.rows[FIRST]
        self.event('download_progress', 42.0, 'Détail de test', 12, 1234567)
        self.assertEqual(item.data(4, ROLE), 42.0)
        self.assertTrue(item.text(5).endswith('/s'))
        media = Path(self.output.name) / 'résultat.mkv'
        media.write_bytes(b'media')
        self.event('download_done', [str(media)], self.output.name)
        self.assertIs(self.rows[FIRST], item)
        self.assertEqual(item.data(3, ROLE), 'done')
        self.assertEqual(item.data(4, ROLE), 100)
        self.assertEqual(self.download.call_args.args[0].url, SECOND)
        self.assertEqual(self.a.download_table.selected_url(), THIRD)
        self.tree.setCurrentItem(item)
        self.assertTrue(self.a.selected_video_panel.isVisible())
        self.assertIn('Chapitres et détails.', self.a.selected_video_description.toPlainText())

        with patch.object(self.a.preferences, 'setValue') as save, patch.object(self.a.preferences, 'sync'):
            save_checkpoint(self.a, flush=True)
        payload = save.call_args.args[1]
        self.assertNotIn('timedtext', payload)
        saved = json.loads(payload)
        self.assertEqual(saved['active']['request'][0], SECOND)
        restored = m.YoutubeDownloaderApp(list_view=True)
        try:
            with patch.object(restored.preferences, 'value', return_value=payload):
                restore_checkpoint(restored)
            self.assertTrue(restored.download_retry_pending)
            self.assertEqual(restored.download_table.selected_url(), FIRST)
            self.assertEqual(restored.download_table.rows[FIRST].data(3, ROLE), 'done')
            self.assertEqual(restored.download_table.rows[SECOND].data(3, ROLE), 'retry')
            self.assertIn('Chapitres et détails.', restored.selected_video_description.toPlainText())
            menu = restored.download_table.line_menu(restored.download_table.rows[FIRST])
            next(action for action in menu.actions() if action.text() == 'Retirer de la liste').trigger()
            self.assertNotIn(FIRST, restored.download_table.rows)
            self.assertTrue(media.is_file())
        finally:
            restored.dispose()

    def test_pause_and_resume_keep_the_request_and_row(self):
        self.prepare(FIRST)
        self.a._start_download()
        first_request = self.download.call_args.args[0]
        item = self.rows[FIRST]
        self.event('download_progress', 38, '', None, 2000)
        self.assertTrue(self.a.download_panel.isHidden())
        menu = self.table.line_menu(item)
        self.assertEqual([action.text() for action in menu.actions()[:2]],
                         ['Arrêter le téléchargement', 'Mettre en pause'])
        with patch.object(self.a.orchestrator, 'cancel'):
            menu.actions()[1].trigger()
        self.event('download_cancelled')
        self.assertIs(self.rows[FIRST], item)
        self.assertEqual(item.data(3, ROLE), 'retry')
        self.assertEqual(item.data(4, ROLE), 38)
        menu = self.table.line_menu(item)
        self.assertEqual(menu.actions()[0].text(), 'Reprendre')
        menu.actions()[0].trigger()
        self.assertEqual(self.download.call_args.args[0], first_request)
        self.assertEqual(item.data(3, ROLE), 'active')

    def test_subtitle_retry_menu_queues_only_missing_languages_for_the_selected_row(self):
        self.prepare(FIRST)
        self.a._set_selected_subtitles(['en-orig', 'fr'])
        self.a._start_download()
        self.prepare(SECOND)
        self.a._start_download()
        media = Path(self.output.name) / 'first.mkv'
        media.write_bytes(b'media')
        clip = (2.5, 6.0)
        retry = (FIRST, self.output.name, 'subtitles_retry', '', 'fr', None, clip)
        self.a.events.put(('subtitle_warning', 'SRT failure', retry, ('en-orig',), ('fr',)))
        self.event('download_done', [str(media)], self.output.name)
        item = self.rows[FIRST]
        record = self.a.completed_downloads[FIRST]
        self.assertEqual(record['missing_subtitles'], ['fr'])
        self.assertEqual(record['subtitle_clip'], clip)

        def retry_from_menu():
            menu = self.table.line_menu(item)
            next(action for action in menu.actions() if action.text() == 'Réessayer les sous-titres').trigger()

        retry_from_menu()
        self.assertEqual(item.data(3, ROLE), 'waiting')
        self.assertEqual(self.download.call_args.args[0].url, SECOND)
        self.assertIs(self.a.completed_downloads[FIRST], record)
        self.table.clear_completed(FIRST)
        self.assertIn(FIRST, self.a.completed_downloads)

        other_media = Path(self.output.name) / 'other.mkv'
        other_media.write_bytes(b'other')
        self.event('download_done', [str(other_media)], self.output.name)
        request = self.download.call_args.args[0]
        self.assertEqual((request.url, request.mode, request.subtitle_languages, request.clip),
                         (FIRST, 'subtitles_retry', 'fr', clip))
        self.assertEqual(self.a.download_results, [str(media.resolve())])
        self.assertEqual(item.data(3, ROLE), 'active')

        with patch.object(self.a, '_ask_subtitle_retry') as ask:
            self.event('subtitle_retry_failed', 'Encore indisponible', retry, [], (), ('fr',))
        ask.assert_not_called()
        self.assertEqual(item.data(3, ROLE), 'done')
        self.assertIn('Encore indisponible', item.toolTip(3))
        self.assertEqual(self.a.completed_downloads[FIRST]['paths'], [str(media.resolve())])

        retry_from_menu()
        self.event('download_cancelled')
        self.assertTrue(self.a.completed_downloads[FIRST]['partial'])
        retry_from_menu()
        self.event('subtitle_retry_done', [str(media)], self.output.name)
        result = self.a.completed_downloads[FIRST]
        self.assertFalse(result['partial'])
        self.assertEqual(result['formats'], record['formats'])
        self.assertEqual(result['subtitles'], ['en-orig', 'fr'])
        self.assertEqual(result['paths'], [str(media.resolve())])
        menu = self.table.line_menu(item)
        self.assertNotIn('Réessayer les sous-titres', [action.text() for action in menu.actions()])

    def test_legacy_partial_subtitle_row_is_retryable_after_restoring(self):
        payload = json.dumps({'completed': {FIRST: {
            'data': DATA, 'folder': self.output.name, 'paths': [], 'partial': True,
            'mode': 'video', 'subtitles': ['en-orig', 'fr'],
            'summary': 'Sous-titres : SRT\nExtrait : 00:00:02.500 → 00:00:08\nConteneur : MKV',
        }}})
        with patch.object(self.a.preferences, 'value', return_value=payload):
            restore_checkpoint(self.a)
        menu = self.table.line_menu(self.rows[FIRST])
        next(action for action in menu.actions() if action.text() == 'Réessayer les sous-titres').trigger()
        request = self.download.call_args.args[0]
        self.assertEqual((request.subtitle_languages, request.clip), ('en-orig,fr', (2.5, 8.0)))

    def test_failed_row_shows_error_and_can_be_requeued_from_the_menu(self):
        self.prepare(FIRST)
        self.a._start_download()
        request = self.download.call_args.args[0]
        self.prepare(SECOND)
        self.a._start_download()

        self.event('download_error', 'Test failure')
        item = self.rows[FIRST]
        self.assertEqual(item.data(3, ROLE), 'failed')
        self.assertIn('Test failure', item.toolTip(3))
        self.assertEqual(self.rows[SECOND].data(3, ROLE), 'active')
        menu = self.table.line_menu(item)
        self.assertEqual(menu.actions()[0].text(), 'Reprendre')
        menu.actions()[0].trigger()

        self.assertEqual(item.data(3, ROLE), 'waiting')
        self.assertEqual(self.download.call_count, 2)
        self.event('download_done', [], self.output.name)
        self.assertEqual(self.download.call_args.args[0], request)
        self.assertEqual(item.data(3, ROLE), 'active')

    def test_drag_order_drives_downloads_and_the_saved_queue(self):
        self.prepare(FIRST)
        self.a._start_download()
        for url in (SECOND, THIRD, FOURTH):
            self.prepare(url)
        for url in (FOURTH, THIRD, SECOND):
            self.a._show_queue_tab(url)
            self.a._start_download()
        self.assertEqual(list(self.a.queued_downloads), [SECOND, THIRD, FOURTH])
        worker = self.a.download_thread

        drop = MagicMock()
        drop.source.return_value = self.tree
        rect = self.tree.visualItemRect(self.rows[SECOND])
        drop.position.return_value = QPointF(rect.left() + 10, rect.top() + 1)
        self.tree.dragged_url = FOURTH
        self.tree.dropEvent(drop)
        self.tree.dragged_url = None

        drop.accept.assert_called_once()
        self.assertEqual([self.tree.topLevelItem(i).data(0, ROLE) for i in range(4)], [FIRST, FOURTH, SECOND, THIRD])
        self.assertIs(self.a.download_thread, worker)
        self.assertEqual(self.download.call_count, 1)
        with patch.object(self.a.preferences, 'setValue') as save, patch.object(self.a.preferences, 'sync'):
            save_checkpoint(self.a, flush=True)
        payload = json.loads(save.call_args.args[1])
        self.assertEqual([job['request'][0] for job in payload['waiting']], [FOURTH, SECOND, THIRD])
        self.event('download_done', [], self.output.name)
        self.assertEqual(self.download.call_args.args[0].url, FOURTH)
        self.event('download_done', [], self.output.name)
        self.assertEqual(self.download.call_args.args[0].url, SECOND)

    def test_single_toolbar_and_bottom_bar_show_current_settings(self):
        bar = self.a.download_status_bar
        toolbar = self.table.toolbar
        self.assertIs(toolbar.itemAt(0).widget(), self.table.add_link_button)
        self.assertEqual(self.table.add_link_button.text(), '+ Ajouter un lien')
        self.assertEqual(self.tree.header().logicalIndex(0), SELECTION)
        self.assertEqual(self.tree.header().logicalIndex(1), 0)
        self.assertEqual(self.table.select_all.text(), '')
        self.assertEqual(self.table.select_all.toolTip(), 'Tout sélectionner')
        self.assertEqual(self.table.select_all.accessibleName(), 'Tout sélectionner')
        self.assertEqual(self.tree.columnWidth(SELECTION), 30)
        self.assertIs(self.table.select_all.parentWidget(), self.tree.header().viewport())
        for index, button in enumerate((self.table.play_button, self.table.pause_button,
                                        self.table.stop_button, self.table.remove_button), 1):
            self.assertIs(toolbar.itemAt(index).widget(), button)
        self.assertIs(toolbar.itemAt(toolbar.count() - 1).widget(), self.a.options_button)
        self.assertIs(toolbar.itemAt(toolbar.count() - 2).widget(), self.a.pin_button)
        self.assertEqual(bar.layout().indexOf(bar.settings_divider), bar.layout().indexOf(bar.defaults_button) + 1)
        self.assertEqual(bar.layout().indexOf(bar.rate_button), bar.layout().indexOf(bar.settings_divider) + 1)
        self.assertFalse(self.a.rate_limit_spinbox.isVisible())
        self.assertTrue(bar.rate_button.isVisible())
        self.assertTrue(bar.defaults_button.isVisible())
        with patch.object(self.table, 'open_defaults') as defaults:
            bar.defaults_button.click()
            action = next(action for action in self.a.options_menu.actions() if action.text() == 'Réglages par défaut…')
            action.trigger()
            self.assertEqual(defaults.call_count, 2)
        shutdown = self.a.shutdown_after_downloads_check
        self.assertIs(shutdown.parentWidget(), bar)
        self.assertTrue(shutdown.isVisible())
        self.assertFalse(shutdown.isChecked())
        self.assertTrue(self.a.options_button.isVisible())
        self.assertFalse(self.table.findChildren(QLineEdit, options=Qt.FindChildOption.FindDirectChildrenOnly))
        self.assertTrue(self.a.download_panel.isHidden())
        with patch.object(self.a.preferences, 'setValue'), patch.object(self.a.preferences, 'sync'):
            self.a._save_format_defaults({'container': 'MKV', 'video': '1080', 'audio': 'fr',
                                          'subtitles': ['en', 'original', 'fr']})
            self.assertEqual(bar.defaults_button.text(), 'MKV · 1080p · Audio FR · SRT EN, VO +1')
            self.assertIn('Anglais, Langue d’origine, Français', bar.defaults_button.toolTip())
            bar.rate_button.click()
            self.assertTrue(self.a.rate_limit_spinbox.isVisible())
            self.a.rate_unit_combo.setCurrentText('Mbit/s')
            self.a.rate_limit_spinbox.setValue(2)
            self.a.apply_rate_button.click()
            self.assertEqual(bar.rate_button.text(), '2 Mbit/s')
            self.a.rate_unit_combo.setCurrentText('ko/s')
            self.assertEqual(bar.rate_button.text(), '250 ko/s')
            self.a.rate_limit_spinbox.setValue(0)
            self.assertEqual(bar.rate_button.text(), 'Illimité')
        self.assertFalse(self.a.rate_limit_spinbox.isVisible())

    def test_check_column_toggles_rows_without_modifiers_and_follows_selection(self):
        for url in (FIRST, SECOND, THIRD):
            self.prepare(url)
        self.tree.clearSelection()
        header = self.table.select_all
        self.assertTrue(header.isVisible())
        def click(url):
            index = self.tree.indexFromItem(self.rows[url], SELECTION)
            QTest.mouseClick(self.tree.viewport(), Qt.MouseButton.LeftButton,
                             pos=self.tree.visualRect(index).center())

        click(FIRST)
        click(SECOND)
        self.assertEqual(self.table.target_urls(), (FIRST, SECOND))
        self.assertEqual(self.a.queue_view_url, THIRD)
        self.assertEqual(header.checkState(), Qt.CheckState.PartiallyChecked)
        self.assertTrue(self.table.play_button.isEnabled())
        click(FIRST)
        self.assertEqual(self.table.target_urls(), (SECOND,))
        self.assertEqual(self.rows[FIRST].checkState(SELECTION), Qt.CheckState.Unchecked)
        self.a._move_download_list_item(SECOND, 0)
        self.assertEqual(self.rows[SECOND].checkState(SELECTION), Qt.CheckState.Checked)
        QTest.mouseClick(header, Qt.MouseButton.LeftButton, pos=QPoint(7, header.height() // 2))
        self.assertEqual(self.table.target_urls(), (SECOND, FIRST, THIRD))
        self.assertTrue(all(row.checkState(SELECTION) == Qt.CheckState.Checked for row in self.rows.values()))
        QTest.keyClick(self.tree, Qt.Key.Key_Escape)
        self.assertTrue(all(row.checkState(SELECTION) == Qt.CheckState.Unchecked for row in self.rows.values()))
        self.rows[THIRD].setCheckState(SELECTION, Qt.CheckState.Checked)
        self.assertEqual(self.table.target_urls(), (THIRD,))

    def test_checkbox_header_follows_horizontal_scrolling(self):
        self.a.resize(780, 570)
        self.prepare(FIRST)
        check = self.table.select_all
        bar = self.tree.horizontalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        for position in (bar.maximum(), 0):
            bar.setValue(position)
            application().processEvents()
            self.assertEqual(check.x(), self.tree.header().sectionViewportPosition(SELECTION))

    def test_taskbar_drop_while_minimized_queues_link_and_keeps_transfer(self):
        self.prepare(FIRST)
        self.a._start_download()
        self.a.showMinimized()
        target = TaskbarDrop(self.a)
        self.addCleanup(target.deleteLater)
        target.resize(46, 48)
        target.show()
        application().processEvents()
        self.assertTrue(target.isVisible())
        self.assertTrue(self.a.isMinimized())

        def drop(mime, action=Qt.DropAction.CopyAction):
            args = (action, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            enter = QDragEnterEvent(QPoint(15, 15), *args)
            application().sendEvent(target, enter)
            if not enter.isAccepted():
                return False
            event = QDropEvent(QPointF(15, 15), *args)
            application().sendEvent(target, event)
            application().processEvents()
            return event.isAccepted()

        mime = QMimeData()
        mime.setText('https://example.org/other')
        self.assertFalse(drop(mime))
        mime.setUrls([QUrl(SECOND)])
        self.assertFalse(drop(mime, Qt.DropAction.MoveAction))
        self.assertTrue(drop(mime))
        self.assertFalse(target.isVisible())
        self.assertTrue(self.a.isMinimized())
        self.assertEqual(self.a.pending_urls, [SECOND])
        target.show()
        mime = QMimeData()
        mime.setData('text/x-moz-url', (THIRD + '\nExample').encode('utf-16-le'))
        self.assertTrue(drop(mime, Qt.DropAction.LinkAction))
        self.assertEqual(self.a.download_list_order, [FIRST, SECOND, THIRD])
        self.assertEqual(self.a.active_queue_url, FIRST)
        self.download.assert_called_once()

    def test_taskbar_target_is_limited_to_the_nearby_button(self):
        buttons = [(541, 1027, 589, 1080), (-936, 1400, -890, 1440)]
        self.assertIsNone(nearby_button(buttons, 100, 1030))
        self.assertEqual(nearby_button(buttons, 552, 1010), buttons[0])
        self.assertEqual(nearby_button(buttons, -913, 1432), buttons[1])

    def test_select_all_tracks_partial_selection_new_links_and_keyboard(self):
        check = self.table.select_all
        self.assertFalse(check.isEnabled())
        self.prepare(FIRST)
        self.prepare(SECOND)
        self.tree.clearSelection()
        self.assertEqual(check.checkState(), Qt.CheckState.Unchecked)
        self.rows[FIRST].setSelected(True)
        self.assertEqual(check.checkState(), Qt.CheckState.PartiallyChecked)
        check.click()
        self.assertEqual(check.checkState(), Qt.CheckState.Checked)
        self.assertEqual(self.table.target_urls(), (FIRST, SECOND))
        self.a._url_link_submitted(THIRD)
        self.assertEqual(check.checkState(), Qt.CheckState.PartiallyChecked)
        self.assertEqual(self.table.target_urls(), (FIRST, SECOND))
        QTest.keyClick(self.tree, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(check.checkState(), Qt.CheckState.Checked)
        check.click()
        self.assertFalse(self.table.target_urls())
        for button in (self.table.play_button, self.table.pause_button,
                       self.table.stop_button, self.table.remove_button):
            self.assertFalse(button.isEnabled())
        check.click()
        self.assertEqual(self.table.target_urls(), (FIRST, SECOND, THIRD))
        QTest.keyClick(self.tree, Qt.Key.Key_Escape)
        self.assertEqual(check.checkState(), Qt.CheckState.Unchecked)

    def test_pin_keeps_window_visible_and_selection_intact(self):
        self.prepare(FIRST)
        flag = Qt.WindowType.WindowStaysOnTopHint
        self.assertFalse(self.a.windowFlags() & flag)
        for enabled in (True, False):
            self.a.pin_button.click()
            application().processEvents()
            self.assertEqual(bool(self.a.windowFlags() & flag), enabled)
            self.assertTrue(self.a.isVisible())
            self.assertEqual(self.table.selected_urls(), {FIRST})

    def test_preview_requests_are_bounded_and_continue_after_failure(self):
        self.mock(self.a, '_start_next_queue_analysis')
        self.a._request_tab_preview = request_tab_preview.__get__(self.a)
        with patch.object(m.threading, 'Thread') as thread:
            for url in (FIRST, SECOND, THIRD, FOURTH):
                self.a._url_link_submitted(url)
            self.assertEqual(thread.call_count, 6)
            with patch.object(m.urllib.request, 'urlopen', side_effect=OSError('offline')):
                for worker in thread.call_args_list[:2]:
                    worker.kwargs['target']()
            self.a._poll_events()
            self.assertEqual(thread.call_count, 8)

    def test_preview_burst_updates_only_matching_rows_and_reuses_background_streams(self):
        self.mock(self.a, '_start_next_queue_analysis')
        self.prepare(FIRST)
        self.a._url_link_submitted(SECOND)
        self.a._url_link_submitted(THIRD)
        self.a.tab_analysis_data[(THIRD, self.a.access_var.get())] = dict(DATA, id='unplanned12')
        self.a._render_download_queue()
        self.assertEqual(self.a.queue_tabs.count(), 0)
        with patch.object(self.a, '_list_default_streams', wraps=self.a._list_default_streams) as streams:
            self.a._render_download_queue()
            streams.assert_not_called()
        with patch.object(self.table, 'refresh', wraps=self.table.refresh) as full, \
                patch.object(self.table, 'refresh_preview', wraps=self.table.refresh_preview) as preview:
            self.a.events.put(('thumbnail', 'queued12345', image_bytes('#388fc4')))
            self.event('tab_preview_title', 'queued12345', 'Titre en arrière-plan')
            full.assert_not_called()
            preview.assert_called_once()
            self.assertEqual(self.rows[SECOND].text(0), 'Titre en arrière-plan')
            self.assertEqual(self.a.selected_video_title.text(), self.rows[FIRST].text(0))

    def test_control_and_shift_and_rectangle_select_rows_without_opening_streams(self):
        for url in (FIRST, SECOND, THIRD, FOURTH):
            self.prepare(url)
        viewport = self.tree.viewport()
        modifier = Qt.KeyboardModifier
        button = Qt.MouseButton.LeftButton
        points = [self.tree.visualRect(self.tree.indexFromItem(self.rows[url], 0)).center()
                  for url in (FIRST, SECOND, THIRD, FOURTH)]

        QTest.keyClick(self.tree, Qt.Key.Key_A, modifier.ControlModifier)
        self.assertEqual(self.table.selected_urls(), {FIRST, SECOND, THIRD, FOURTH})
        with patch('qt_window.youtube_link_from_mime', return_value=None):
            QTest.keyClick(self.tree, Qt.Key.Key_V, modifier.ControlModifier)
        self.assertEqual(self.table.selected_urls(), {FIRST, SECOND, THIRD, FOURTH})
        QTest.mouseClick(viewport, button, pos=points[0])
        QTest.mouseClick(viewport, button, modifier.ShiftModifier, points[2])
        self.assertEqual(self.table.selected_urls(), {FIRST, SECOND, THIRD})
        QTest.mouseClick(viewport, button, modifier.ControlModifier, points[1])
        self.assertEqual(self.table.selected_urls(), {FIRST, THIRD})
        QTest.mousePress(viewport, button, modifier.ControlModifier, points[2])
        QTest.mouseMove(viewport, points[3])
        self.assertTrue(self.tree.selection_band.isVisible())
        QTest.mouseRelease(viewport, button, modifier.ControlModifier, points[3])
        self.assertEqual(self.table.selected_urls(), {FIRST, THIRD, FOURTH})
        self.assertFalse(self.table.stream_popup.isVisible())
        self.a._render_download_queue()
        self.assertEqual(self.table.selected_urls(), {FIRST, THIRD, FOURTH})
        self.assertEqual(self.table.deselect.accessibleDescription(), '3 lignes sélectionnées')
        QTest.keyClick(self.tree, Qt.Key.Key_Escape)
        self.assertFalse(self.table.selected_urls())
        self.assertTrue(self.table.deselect.isHidden())
        self.assertEqual(self.table.deselect.accessibleDescription(), '')

    def test_rectangle_selection_scrolls_and_keeps_the_starting_rows(self):
        self.a.resize(780, 570)
        urls = [f'https://youtu.be/listitem{index:03d}' for index in range(24)]
        for url in urls:
            self.a._url_link_submitted(url)
        application().processEvents()
        bar = self.tree.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        bar.setValue(0)
        viewport = self.tree.viewport()
        button = Qt.MouseButton.LeftButton
        modifier = Qt.KeyboardModifier.ControlModifier
        self.tree.clearSelection()
        self.rows[urls[0]].setSelected(True)
        start = self.tree.visualRect(self.tree.indexFromItem(self.rows[urls[1]], 0)).center()
        edge = QPoint(start.x(), viewport.height() - 2)
        QTest.mousePress(viewport, button, modifier, start)
        QTest.mouseMove(viewport, edge)
        visible_count = len(self.table.selected_urls())
        for _ in range(30):
            if bar.value() >= 2:
                break
            QTest.qWait(20)
        try:
            self.assertGreater(bar.value(), 0)
            self.assertGreater(len(self.table.selected_urls()), visible_count)
            self.assertTrue({urls[0], urls[1]}.issubset(self.table.selected_urls()))
        finally:
            QTest.mouseRelease(viewport, button, modifier, edge)
        self.assertFalse(self.tree.selection_scroll_timer.isActive())

    def start_all(self):
        for url in (FIRST, SECOND, THIRD):
            self.prepare(url)
        self.tree.clearSelection()
        QTest.mouseClick(self.table.select_all, Qt.MouseButton.LeftButton)
        self.table.play_button.click()

    def test_stop_all_before_deferred_start_keeps_every_link(self):
        self.start_all()
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes):
            self.table.stop_button.click()
        application().processEvents()
        self.download.assert_not_called()
        self.assertFalse(self.a.queued_downloads)
        self.assertEqual(self.table.target_urls(), (FIRST, SECOND, THIRD))

    def test_pause_all_before_deferred_start_then_stop_keeps_every_link(self):
        self.start_all()
        self.table.pause_button.click()
        application().processEvents()
        self.download.assert_not_called()
        self.assertEqual(self.a.active_queue_url, FIRST)
        self.assertEqual(len(self.a.queued_downloads), 3)
        self.assertTrue(all(job.get('paused') for job in self.a.queued_downloads.values()))
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes):
            self.table.stop_button.click()
        self.assertFalse(self.a.queued_downloads)
        self.assertEqual(self.table.target_urls(), (FIRST, SECOND, THIRD))

    def test_stop_all_during_pause_also_stops_the_active_item(self):
        self.start_all()
        application().processEvents()
        self.assertEqual(self.table.pause_button.text(), 'Pause (3)')
        self.assertEqual(self.table.stop_button.text(), 'Arrêter (3)')
        with patch.object(self.a.orchestrator, 'cancel', wraps=self.a.orchestrator.cancel) as cancel:
            self.table.pause_button.click()
            self.assertTrue(self.a.cancel_requested)
            self.assertEqual(self.rows[FIRST].text(3), 'Mise en pause…')
            self.assertFalse(self.table.pause_button.isEnabled())
            self.assertTrue(self.table.stop_button.isEnabled())
            self.assertEqual(self.table.stop_button.text(), 'Arrêter (3)')
            with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes) as confirm:
                self.table.stop_button.click()
            self.assertIn('3 téléchargements', confirm.call_args.args[2])
            cancel.assert_called_once()
            self.event('download_cancelled')
        self.assertFalse(self.a.queued_downloads)
        self.assertIsNone(self.a.active_download_job)
        self.assertEqual(self.table.target_urls(), (FIRST, SECOND, THIRD))
        self.assertFalse(self.table.stop_button.isEnabled())
        self.assertTrue(self.table.play_button.isEnabled())
        self.download.assert_called_once()

    def test_pausing_selected_download_advances_queue_and_preserves_progress_and_totals(self):
        for url in (FIRST, SECOND, THIRD):
            self.prepare(url)
            self.a._start_download()
        size = self.a._list_job_size_bytes(self.a.active_download_job)
        self.event('download_progress', 35, '', 9, 100)
        self.assertEqual(self.a._list_download_totals(), (100, size * 3, False, 9 + size * 2 / 100))
        self.tree.clearSelection()
        self.rows[FIRST].setSelected(True)
        cancel = self.mock(self.a.orchestrator, 'cancel')
        self.table.pause_button.click()
        cancel.assert_called_once()
        self.event('download_cancelled')
        self.assertEqual(self.download.call_args.args[0].url, SECOND)
        self.assertEqual(self.rows[FIRST].data(3, ROLE), 'paused')
        self.assertEqual(self.rows[FIRST].data(4, ROLE), 35)
        self.assertEqual(self.table.selected_urls(), {FIRST})

        self.table.select_all.click()
        self.table.pause_button.click()
        self.event('download_cancelled')
        self.assertEqual(self.download.call_count, 2)
        self.assertTrue(all(job.get('paused') for job in self.a.queued_downloads.values()))
        with patch.object(self.a.preferences, 'setValue') as save, patch.object(self.a.preferences, 'sync'):
            save_checkpoint(self.a, flush=True)
        payload = json.loads(save.call_args.args[1])
        self.assertIsNone(payload['active'])
        self.assertTrue(all(job['paused'] for job in payload['waiting']))
        restored = m.YoutubeDownloaderApp(list_view=True)
        try:
            with patch.object(restored.preferences, 'value', return_value=json.dumps(payload)):
                restore_checkpoint(restored)
            with patch.object(restored.orchestrator, 'download') as launch:
                restored._activate_next_queued_url(keep_prepared=True)
            launch.assert_not_called()
            self.assertEqual(restored.download_table.rows[FIRST].data(4, ROLE), 35)
            self.assertTrue(all(job.get('paused') for job in restored.queued_downloads.values()))
        finally:
            restored.dispose()
        self.tree.clearSelection()
        self.rows[THIRD].setSelected(True)
        self.table.play_button.click()
        self.assertEqual(self.download.call_args.args[0].url, THIRD)
        self.assertTrue(self.a.queued_downloads[FIRST]['paused'])

    def test_right_click_applies_to_all_selected_rows(self):
        for url in (FIRST, SECOND, THIRD, FOURTH):
            self.prepare(url)
            self.a._start_download()
        self.tree.clearSelection()
        for url in (SECOND, THIRD):
            self.rows[url].setSelected(True)

        viewport = self.tree.viewport()
        point = self.tree.visualRect(self.tree.indexFromItem(self.rows[SECOND], 0)).center()
        QTest.mouseClick(viewport, Qt.MouseButton.RightButton, pos=point)
        self.assertEqual(self.table.selected_urls(), {SECOND, THIRD})
        menu = self.table.line_menu(self.rows[SECOND])
        actions = {action.text(): action for action in menu.actions()}
        actions['Pause'].trigger()
        self.assertTrue(self.a.queued_downloads[SECOND]['paused'])
        self.assertTrue(self.a.queued_downloads[THIRD]['paused'])
        self.assertFalse(self.a.queued_downloads[FOURTH].get('paused'))
        self.assertEqual(self.a.active_queue_url, FIRST)

        menu = self.table.line_menu(self.rows[THIRD])
        actions = {action.text(): action for action in menu.actions()}
        actions['Démarrer / reprendre'].trigger()
        self.assertFalse(self.a.queued_downloads[SECOND].get('paused'))
        self.assertFalse(self.a.queued_downloads[THIRD].get('paused'))
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes) as confirm:
            actions['Supprimer'].trigger()
        self.assertIn('2 lignes', confirm.call_args.args[2])
        self.assertEqual(set(self.rows), {FIRST, FOURTH})

    def test_right_click_adds_only_analyzed_selection_with_each_rows_settings(self):
        self.prepare(FIRST)
        self.a._start_download()
        self.prepare(SECOND)
        self.a._select_mode('video_only')
        self.a._toggle_advanced(True)
        self.a.container_var.set('MP4')
        self.a._refresh_resolution_choices()
        video_selection = self.a._selection()
        self.prepare(THIRD)
        self.a._select_mode('audio')
        audio_selection = self.a._selection()
        self.prepare(FOURTH)

        self.tree.clearSelection()
        for url in (FIRST, SECOND, THIRD):
            self.rows[url].setSelected(True)
        menu = self.table.line_menu(self.rows[SECOND])
        add = next(action for action in menu.actions() if action.text() == 'Ajouter à la file')
        self.a._request_download_folder.reset_mock()
        add.trigger()

        self.a._request_download_folder.assert_called_once_with()
        self.download.assert_called_once()
        self.assertEqual(self.a.active_queue_url, FIRST)
        self.assertEqual(list(self.a.queued_downloads), [SECOND, THIRD])
        self.assertEqual(self.a.queued_downloads[SECOND]['selection'], video_selection)
        self.assertEqual(self.a.queued_downloads[SECOND]['request'],
                         (SECOND, self.output.name, 'video_only', video_selection['format'], None, 'mp4', None))
        self.assertEqual(self.a.queued_downloads[THIRD]['selection'], audio_selection)
        self.assertEqual(self.a.queued_downloads[THIRD]['request'][:3], (THIRD, self.output.name, 'audio'))
        self.assertEqual(self.table.selected_urls(), {FIRST, SECOND, THIRD})
        self.assertNotIn('Ajouter à la file', [action.text() for action in self.table.line_menu(self.rows[SECOND]).actions()])

    def test_start_button_queues_selected_analyzed_videos_in_list_order(self):
        self.prepare(FIRST)
        self.a.download_defaults = dict(DEFAULT_FORMATS, container='MP4', video='1080')
        self.a._url_link_submitted(SECOND)
        self.a.tab_analysis_data[(SECOND, self.a.access_var.get())] = dict(DATA, title='Analyse en arrière-plan')
        self.prepare(THIRD)
        self.a._url_link_submitted(FOURTH)
        self.a._render_download_queue()
        self.tree.clearSelection()
        self.assertFalse(self.table.play_button.isEnabled())
        for url in (SECOND, FOURTH, FIRST):
            self.rows[url].setSelected(True)
        self.assertTrue(self.table.play_button.isEnabled())

        self.a._request_download_folder.return_value = ''
        self.table.play_button.click()
        self.assertFalse(self.a.queued_downloads)
        self.download.assert_not_called()

        self.a._request_download_folder.return_value = self.output.name
        self.a._request_download_folder.reset_mock()
        self.table.play_button.click()
        application().processEvents()
        self.a._request_download_folder.assert_called_once_with()
        self.assertEqual(self.download.call_args.args[0].url, FIRST)
        self.assertEqual(set(self.a.queued_downloads), {SECOND})
        self.assertEqual(self.a.queued_downloads[SECOND]['request'],
                         (SECOND, self.output.name, 'video', '1080+source129', None, 'mp4', None))
        self.event('download_done', [], self.output.name)
        self.assertEqual(self.download.call_args.args[0].url, SECOND)

    def test_start_menu_resumes_paused_rows_and_queues_analyzed_rows(self):
        self.prepare(FIRST)
        self.a._start_download()
        original_request = self.download.call_args.args[0]
        self.a._pause_list_downloads((FIRST,))
        self.event('download_cancelled')
        self.prepare(SECOND)
        self.tree.clearSelection()
        for url in (FIRST, SECOND):
            self.rows[url].setSelected(True)
        menu = self.table.line_menu(self.rows[SECOND])
        start = next(action for action in menu.actions() if action.text() == 'Démarrer / reprendre')
        self.assertTrue(start.isEnabled())

        self.a._request_download_folder.return_value = ''
        start.trigger()
        self.assertTrue(self.a.queued_downloads[FIRST]['paused'])
        self.download.assert_called_once()

        self.a._request_download_folder.return_value = self.output.name
        start.trigger()
        self.assertEqual(self.download.call_args.args[0], original_request)
        self.assertEqual(list(self.a.queued_downloads), [SECOND])
        self.event('download_done', [], self.output.name)
        self.assertEqual(self.download.call_args.args[0].url, SECOND)

    def test_batch_queue_uses_saved_audio_choices_without_format_ids(self):
        self.prepare(FIRST)
        self.a._select_mode('audio')
        expected = self.a._selection()
        saved = self.a._capture_tab_settings()
        saved.pop('audio_ids')
        self.prepare(SECOND)
        self.a.queue_tab_settings[FIRST] = saved
        self.tree.clearSelection()
        for url in (FIRST, SECOND):
            self.rows[url].setSelected(True)
        menu = self.table.line_menu(self.rows[SECOND])
        next(action for action in menu.actions() if action.text() == 'Ajouter à la file').trigger()
        self.a._request_download_folder.assert_called_once()
        self.assertEqual(self.a.queued_downloads[FIRST]['selection'], expected)
        self.assertEqual(self.a.queued_downloads[FIRST]['settings']['audio_ids'], [expected['format']])

    def test_stop_keeps_links_and_remove_uses_selection_and_preserves_files(self):
        for url in (FIRST, SECOND, THIRD):
            self.prepare(url)
            self.a._start_download()
        media = Path(self.output.name) / 'video.mkv'
        media.write_bytes(b'video')
        self.event('download_done', [str(media)], self.output.name)
        self.tree.clearSelection()
        self.rows[THIRD].setSelected(True)
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes):
            self.table.stop_button.click()
            self.assertNotIn(THIRD, self.a.queued_downloads)
            self.assertIn(THIRD, self.rows)
            self.table.remove_button.click()
            self.assertNotIn(THIRD, self.rows)
            self.assertIn(FIRST, self.rows)
            self.assertEqual(self.a.active_queue_url, SECOND)

            self.tree.clearSelection()
            self.assertFalse(self.table.remove_button.isEnabled())
            self.table.select_all.click()
            with patch.object(self.a.orchestrator, 'cancel') as cancel:
                self.table.remove_button.click()
            cancel.assert_called_once()
            self.event('download_cancelled')
        self.assertFalse(self.rows)
        self.assertTrue(media.is_file())

    def test_reanalysis_of_an_active_video_keeps_its_request_and_refreshes_its_description(self):
        self.prepare(FIRST, dict(DATA, description='Première description'))
        self.a._start_download()
        worker, job = self.a.download_thread, self.a.active_download_job
        self.event('download_progress', 40, '', None, None)
        engine = self.reanalyze(FIRST)
        self.assertIn('Nouvelle analyse en cours', self.rows[FIRST].toolTip(3))
        self.analysis_result(engine, 'analysis_ok', dict(DATA, description='Nouvelle description'))
        self.assertEqual(self.a.selected_video_description.toPlainText(), 'Nouvelle description')
        self.assertIs(self.a.download_thread, worker)
        self.assertIs(self.a.active_download_job, job)
        self.assertEqual(job['data']['description'], 'Première description')
        self.assertEqual(self.a.download_progress_value, 40)
        self.download.assert_called_once()
        self.event('download_done', [], self.output.name)
        self.assertEqual(self.a.completed_downloads[FIRST]['data']['description'], 'Nouvelle description')

    def test_reanalysis_error_keeps_a_programmed_video_while_another_download_runs(self):
        self.prepare(FIRST)
        self.a._start_download()
        self.prepare(SECOND, dict(DATA, description='Description conservée'))
        self.a._start_download()
        queued = self.a.queued_downloads[SECOND]
        engine = self.reanalyze(SECOND)
        self.analysis_result(engine, 'analysis_error', 'Erreur de test')
        self.assertIn('Relance de l’analyse échouée', self.rows[SECOND].toolTip(3))
        self.assertEqual(self.a.selected_video_description.toPlainText(), 'Description conservée')
        self.assertIs(self.a.queued_downloads[SECOND], queued)
        engine = self.reanalyze(SECOND)
        self.analysis_result(engine, 'analysis_ok', dict(DATA, description='Description actualisée'))
        self.assertEqual(self.a.selected_video_description.toPlainText(), 'Description actualisée')
        self.assertIs(self.a.queued_downloads[SECOND], queued)

    def test_reanalysis_can_refresh_a_completed_row_without_replacing_its_results(self):
        self.prepare(FIRST)
        self.a._start_download()
        engine = self.reanalyze(FIRST)
        self.event('download_done', [], self.output.name)
        self.assertEqual(self.rows[FIRST].data(3, ROLE), 'done')
        record = self.a.completed_downloads[FIRST]
        self.analysis_result(engine, 'analysis_ok', dict(DATA, description='Description après la fin', formats=[]))
        self.assertEqual(self.rows[FIRST].data(3, ROLE), 'done')
        updated = self.a.completed_downloads[FIRST]
        self.assertEqual(updated['data']['formats'], record['data']['formats'])
        self.assertEqual(updated['paths'], record['paths'])
        self.assertEqual(self.a.selected_video_description.toPlainText(), 'Description après la fin')
        engine = self.reanalyze(FIRST)
        self.analysis_result(engine, 'analysis_ok', dict(DATA, description='Description depuis le menu Terminé'))
        self.assertEqual(self.a.selected_video_description.toPlainText(), 'Description depuis le menu Terminé')

    def test_configures_the_selected_row_and_sets_the_container_from_its_menu(self):
        self.prepare(FIRST)
        self.prepare(SECOND)
        self.assertFalse(self.tree.rootIsDecorated())
        self.assertFalse(self.tree.itemsExpandable())
        self.assertEqual(self.rows[FIRST].childCount(), 0)
        self.assertEqual([self.tree.headerItem().text(i) for i in (VIDEO, AUDIO, SUBTITLES)],
                         ['Vidéo', 'Audio', 'Sous-titres'])
        self.assertTrue(self.a.video_settings_panel.isHidden())
        children = self.open_streams(FIRST, VIDEO)
        self.assertEqual(self.a.queue_view_url, FIRST)
        children['video', '1080'].setCheckState(0, Qt.CheckState.Checked)
        self.assertEqual(children['video', '720'].checkState(0), Qt.CheckState.Unchecked)
        self.assertIn('1080p', self.rows[FIRST].text(VIDEO))
        self.table.stream_popup.close()

        self.assertTrue(self.a.video_action_panel.isHidden())
        menu = self.table.line_menu(self.rows[FIRST])
        container = next(action.menu() for action in menu.actions() if action.text().startswith('Conteneur'))
        next(action for action in container.actions() if action.text() == 'MP4').trigger()
        self.assertEqual(self.a.container_var.get(), 'MP4')
        children = self.open_streams(FIRST, AUDIO)
        children['group', 'audio'].setCheckState(0, Qt.CheckState.Unchecked)
        self.assertEqual(children['audio', 'source129'].checkState(0), Qt.CheckState.Unchecked)
        self.assertTrue(self.rows[FIRST].text(AUDIO).startswith('Aucun'))
        self.table.stream_popup.close()

        self.a.download_button.click()
        request = self.download.call_args.args[0]
        self.assertEqual((request.url, request.mode, request.format_id, request.container),
                         (FIRST, 'video_only', '1080', 'mp4'))

    def test_title_column_can_be_resized_and_the_video_details_show_the_full_description(self):
        description = 'Chapitre 1\n\n' + 'Description complète de cette vidéo.\n' * 30
        self.prepare(FIRST, dict(DATA, description=description))
        header = self.tree.header()
        self.assertEqual(header.sectionResizeMode(0), QHeaderView.ResizeMode.Interactive)
        with patch.object(self.a.preferences, 'setValue') as write:
            header.resizeSection(0, 420)
        self.assertEqual(self.tree.columnWidth(0), 420)
        write.assert_called_with('download_title_column_width', 420)
        self.assertTrue(self.a.selected_video_description.isReadOnly())
        self.assertEqual(self.a.selected_video_description.toPlainText(), description.strip())
        self.assertFalse(any(button.text().startswith('Transfert') for button in self.table.findChildren(QPushButton)))

    def test_thumbnail_tracks_the_splitter_and_the_link_opens_in_the_default_browser(self):
        self.prepare(FIRST, dict(DATA, description='Description de test.'))
        self.event('thumbnail', FIRST.rsplit('/', 1)[-1], image_bytes('#388fc4'))
        splitter = self.a.list_detail_pane.parentWidget()
        thumbnail = self.a.selected_video_thumbnail
        identity = self.a.selected_video_panel.layout()
        heights = []
        for detail_height in (240, 350):
            splitter.setSizes([splitter.height() - detail_height, detail_height])
            application().processEvents()
            heights.append(thumbnail.height())
            self.assertEqual(thumbnail.height(), identity.geometry().height())
            self.assertAlmostEqual(thumbnail.width(), thumbnail.height() * 16 / 9, delta=1)
        self.assertGreater(heights[1], heights[0])
        link = self.a.selected_video_url
        self.assertIn(f'href="{FIRST}"', link.text())
        with patch.object(QDesktopServices, 'openUrl') as open_url:
            QTest.mouseClick(link, Qt.MouseButton.LeftButton, pos=QPoint(35, link.height() // 2))
            open_url.assert_called_once_with(QUrl(FIRST))

    def test_saved_defaults_apply_only_to_new_links_and_drive_the_request(self):
        self.prepare(FIRST)
        self.assertIn('720p', self.rows[FIRST].text(VIDEO))
        with patch.object(self.a.preferences, 'value', return_value='{"video": "1080"}'):
            self.assertEqual(self.a._read_format_defaults()['video_codec'], 'auto')
        preset = dict(container='MKV', video='1080', video_codec='AV1', audio='fr', subtitles=['fr', 'en'])
        with patch.object(self.a.preferences, 'setValue') as saved, patch.object(self.a.preferences, 'sync'):
            self.a._save_format_defaults(preset)
        key, payload = saved.call_args.args
        self.assertEqual(key, 'format_defaults')
        with patch.object(self.a.preferences, 'value', return_value=payload):
            self.assertEqual(self.a._read_format_defaults(), preset)

        av1 = dict(DATA['formats'][1], format_id='1080-av1', vcodec='av01', fps=24)
        self.prepare(SECOND, dict(DATA, formats=[*DATA['formats'], av1]))
        second = self.rows[SECOND]
        self.assertIn('1080p · AV1', second.text(VIDEO))
        self.assertIn('AV1', self.a.download_status_bar.defaults_button.text())
        self.assertIn('Français', second.text(AUDIO))
        self.assertIn('Français', second.text(SUBTITLES))
        self.assertIn('Anglais', second.text(SUBTITLES))
        self.assertIn('720p', self.rows[FIRST].text(VIDEO))
        self.a.download_button.click()
        request = self.download.call_args.args[0]
        self.assertEqual(request.format_id, '1080-av1+dub128')
        self.assertEqual(set(request.subtitle_languages.split(',')), {'fr', 'en-orig'})
        self.assertEqual(request.container, 'mkv')

    def test_compact_default_retains_the_smallest_compatible_stream_after_switching_rows(self):
        self.a.download_defaults = dict(DEFAULT_FORMATS, container='MP4', video='1080', video_codec='compact')
        h264 = DATA['formats'][1]
        av1 = dict(h264, format_id='av1-high', vcodec='av01', tbr=10, filesize=600)
        compact = dict(av1, format_id='av1-small', tbr=0.2, filesize=None)
        unknown = dict(av1, format_id='av1-unknown', tbr=None, filesize=None, fps=60)
        smaller_vp9 = dict(av1, format_id='vp9', vcodec='vp9', ext='webm', filesize=125)
        smaller_720 = dict(h264, format_id='720-small', height=720, filesize=100)
        formats = [h264, av1, compact, unknown, smaller_vp9, smaller_720, *DATA['formats'][3:]]
        self.prepare(FIRST, dict(DATA, formats=formats))
        self.assertIn('1080p · AV1', self.rows[FIRST].text(VIDEO))
        self.assertEqual(self.a._selection()['format'], 'av1-small+source129')

        self.prepare(SECOND)
        self.assertEqual(self.table.selected_streams(FIRST, self.table.analyzed_data(FIRST), None)[1]['format_id'],
                         'av1-small')
        self.a._url_link_submitted(THIRD)
        self.a.tab_analysis_data[(THIRD, self.a.access_var.get())] = dict(DATA, formats=formats)
        self.a._render_download_queue()
        self.tree.setCurrentItem(self.rows[FIRST])
        self.tree.clearSelection()
        for url in (FIRST, THIRD):
            self.rows[url].setSelected(True)
        self.table.play_button.click()
        application().processEvents()
        self.assertEqual(self.download.call_args.args[0].format_id, 'av1-small+source129')
        self.assertEqual(self.a.queued_downloads[THIRD]['request'][3], 'av1-small+source129')

    def test_missing_defaults_use_the_nearest_resolution_and_original_audio(self):
        self.prepare(FIRST)
        self.a.download_defaults = dict(container='MP4', video='1080', audio='de', subtitles=[])
        formats = [
            dict(DATA['formats'][0], format_id='480', height=480),
            dict(DATA['formats'][1], format_id='1440', height=1440),
            dict(DATA['formats'][3], format_id='description', language='en-US',
                 abr=192, format_note='descriptive'),
            dict(DATA['formats'][3], format_id='original', language='en-US', format_note='original'),
            DATA['formats'][4],
        ]
        self.a._url_link_submitted(SECOND)
        with patch.object(m.DownloadOrchestrator, 'analyze', return_value=MagicMock()):
            m.YoutubeDownloaderApp._schedule_queue_analysis(self.a, SECOND)
        self.analysis_result(self.a.queue_analysis_orchestrator.engine, 'analysis_ok', dict(DATA, formats=formats))
        self.assertIn('1440p', self.rows[SECOND].text(VIDEO))
        self.assertIn('Anglais', self.rows[SECOND].text(AUDIO))

        self.tree.setCurrentItem(self.rows[SECOND])
        self.a.download_button.click()
        request = self.download.call_args.args[0]
        self.assertEqual(request.format_id, '1440+original')
        self.assertEqual(request.container, 'mp4')

    def test_nearest_default_prefers_the_lower_height_on_a_tie_and_respects_container(self):
        h264 = DATA['formats'][0]
        vp9 = DATA['formats'][2]
        formats = [h264, dict(h264, format_id='1440', height=1440),
                   dict(vp9, format_id='1080-vp9', height=1080)]
        self.a.download_defaults = dict(container='MP4', video='1080', audio='off', subtitles=[])
        self.prepare(FIRST, dict(DATA, formats=formats))
        self.assertIn('720p', self.rows[FIRST].text(VIDEO))
        self.a.download_button.click()
        self.assertEqual(self.download.call_args.args[0].format_id, '720')

    def test_original_audio_default_can_use_opus_when_aac_original_is_missing(self):
        opus = dict(DATA['formats'][3], format_id='original-opus', acodec='opus',
                    ext='webm', format_note='original')
        self.a.download_defaults = dict(container='Auto', video='off', audio='original', subtitles=[])
        self.prepare(FIRST, dict(DATA, formats=[opus, DATA['formats'][4]]))
        self.assertIn('Anglais · Opus', self.rows[FIRST].text(AUDIO))
        self.a.download_button.click()
        request = self.download.call_args.args[0]
        self.assertEqual(request.format_id, 'original-opus')
        self.assertEqual(request.mode, 'audio')

    def test_audio_and_subtitle_provenance_and_subtitle_group_toggle(self):
        fixture = copy.deepcopy(DATA)
        fixture['formats'].append(dict(fixture['formats'][-1], format_id='auto-es', language='es',
                                       format_note='automatically dubbed'))
        fixture['subtitles'] = {'de': [{'url': 'https://example.invalid/de.vtt', 'name': 'Deutsch'}]}
        self.prepare(FIRST, fixture)
        for key, heading in (
            (('audio', 'source129'), 'Pistes d’origine et doublages classiques'),
            (('audio', 'auto-es'), 'Doublages automatiques'),
            (('subtitle', 'de'), 'Sous-titres publiés'),
            (('subtitle', 'en-orig'), 'Transcriptions automatiques'),
            (('subtitle', 'fr'), 'Traductions automatiques'),
        ):
            children = self.open_streams(FIRST, AUDIO if key[0] == 'audio' else SUBTITLES)
            self.assertEqual(children[key].parent().text(0), heading)
        subtitles = children['group', 'subtitle']
        subtitles.setCheckState(0, Qt.CheckState.Checked)
        self.assertTrue(self.a._selected_subtitle())
        subtitles.setCheckState(0, Qt.CheckState.Unchecked)
        self.assertIsNone(self.a._selected_subtitle())


if __name__ == '__main__':
    unittest.main()
