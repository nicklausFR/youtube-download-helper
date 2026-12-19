"""Download list and the format choices available from each row."""
from qt_i18n import bind_text, ui, add_translated, message, tr

from PySide6.QtCore import QItemSelection, QItemSelectionModel, QPoint, QRect, QSize, QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QColor, QDrag, QFont, QIcon, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QFrame, QHBoxLayout, QHeaderView,
    QListWidget, QListWidgetItem, QMenu, QMessageBox, QRubberBand, QSizePolicy, QStyle, QToolButton,
    QStyleOptionToolButton, QStylePainter,
    QStyledItemDelegate, QStyleOptionProgressBar, QTreeWidget, QTreeWidgetItem, QTreeWidgetItemIterator,
)

from core_formats import (LANGUAGE_NAMES, audio_bitrate, audio_content_type, codec_name, estimated_bytes,
                          human_size, language_base, original_language_info, subtitle_choices)
from core_progress import remaining_time_label
from core_selection import clip_range, select_formats
from qt_controls import ArrowCombo
from youtube_access import youtube_video_id


ROLE = Qt.ItemDataRole.UserRole
CHECKED = Qt.CheckState.Checked
UNCHECKED = Qt.CheckState.Unchecked
DEFAULT_FORMATS = {'container': 'Auto', 'video': 'auto', 'video_codec': 'auto', 'audio': 'original', 'subtitles': []}
VIDEO_CODEC_CHOICES = {'auto': 'Automatique', 'compact': 'Le plus compact possible',
                       'H.264': 'H.264', 'H.265': 'H.265 (HEVC)', 'VP9': 'VP9', 'AV1': 'AV1'}
MEDIA_GROUPS = {'video': 'Vidéo', 'audio': 'Audio', 'subtitle': 'Sous-titres (SRT)'}
VIDEO, AUDIO, SUBTITLES = 7, 8, 9
STREAM_COLUMNS = dict(zip((VIDEO, AUDIO, SUBTITLES), MEDIA_GROUPS))
SELECTION = 10  # Displayed first without renumbering the data columns.


def language_name(code):
    return LANGUAGE_NAMES.get(language_base(code), code).capitalize() if code else 'Langue inconnue'


class FormatDefaultsDialog(QDialog):
    def __init__(self, window, preset):
        super().__init__(window)
        bind_text(self, 'setWindowTitle', 'Réglages par défaut')
        self.resize(460, 410)
        layout = window._layout(self, margins=16, spacing=10)
        layout.addWidget(window._label(text='Ces choix s’appliquent aux prochains liens ajoutés.', name='muted', wrap=True))
        fields = QFormLayout()
        layout.addLayout(fields)
        self.container = ArrowCombo()
        self.video = ArrowCombo()
        self.video.addItem('Automatique', 'auto')
        for height in (360, 480, 720, 1080, 1440, 2160, 4320):
            self.video.addItem(f'{height}p si disponible', str(height))
        self.video.addItem('Aucune vidéo', 'off')
        self.video_codec = ArrowCombo()
        for codec, label in VIDEO_CODEC_CHOICES.items():
            self.video_codec.addItem(label, codec)
        bind_text(self.video_codec, 'setToolTip',
                  'Le mode compact choisit la plus petite taille estimée à la résolution retenue, selon le conteneur.')
        self.audio = ArrowCombo()
        self.audio.addItem('Piste originale', 'original')
        self.audio.addItem('Aucun audio', 'off')
        languages = sorted(LANGUAGE_NAMES, key=language_name)
        for code in languages:
            self.audio.addItem(language_name(code) + ' si disponible', code)
        for field, label, key in ((self.container, 'Conteneur', 'container'),
                                  (self.video, 'Résolution vidéo', 'video'),
                                  (self.video_codec, 'Codec vidéo', 'video_codec'),
                                  (self.audio, 'Audio', 'audio')):
            bind_text(field, 'setAccessibleName', label)
            fields.addRow(window._label(text=label), field)
            field.setCurrentIndex(max(0, field.findData(preset.get(key))))
        layout.addWidget(window._label(text='Sous-titres', name='fieldLabel'))
        self.subtitles = QListWidget()
        self.subtitles.setObjectName('defaultSubtitleLanguages')
        bind_text(self.subtitles, 'setAccessibleName', 'Langues des sous-titres par défaut')
        self.subtitles.setAlternatingRowColors(True)
        for code in ('original', *languages):
            item = ui(QListWidgetItem(self.subtitles), text='Langue d’origine' if code == 'original' else language_name(code))
            item.setData(ROLE, code)
            item.setCheckState(CHECKED if code in preset['subtitles'] else UNCHECKED)
        layout.addWidget(self.subtitles, 1)
        self.validation = window._label(text='Choisissez au moins un média ou une langue de sous-titres.', name='muted', wrap=True)
        layout.addWidget(self.validation)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        self.save = buttons.button(QDialogButtonBox.StandardButton.Save)
        bind_text(self.save, 'setText', 'Enregistrer')
        bind_text(buttons.button(QDialogButtonBox.StandardButton.Cancel), 'setText', 'Annuler')
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.update_containers(preferred=preset['container'])
        self.video.currentIndexChanged.connect(self.update_containers)
        self.audio.currentIndexChanged.connect(self.update_containers)
        self.subtitles.itemChanged.connect(self.validate)

    def update_containers(self, *_args, preferred=None):
        previous = preferred or self.container.currentData()
        audio_only = self.video.currentData() == 'off'
        srt_only = audio_only and self.audio.currentData() == 'off'
        choices = ('Auto',) if srt_only else (
            ('Auto', 'M4A', 'MKA', 'WebM') if audio_only else ('Auto', 'MKV', 'MP4', 'WebM'))
        self.container.clear()
        for value in choices:
            self.container.addItem(value, value)
        self.container.setCurrentIndex(max(0, self.container.findData(previous)))
        self.container.setEnabled(not srt_only)
        self.video_codec.setEnabled(not audio_only)
        self.validate()

    def validate(self, *_args):
        choices = self.choices()
        valid = choices['audio'] != 'off' or choices['video'] != 'off' or bool(choices['subtitles'])
        self.validation.setVisible(not valid)
        self.save.setEnabled(valid)

    def choices(self):
        return dict(container=self.container.currentData(), video=self.video.currentData(),
                    video_codec=self.video_codec.currentData(), audio=self.audio.currentData(),
                    subtitles=[self.subtitles.item(index).data(ROLE) for index in range(self.subtitles.count())
                               if self.subtitles.item(index).checkState() == CHECKED])


class ProgressDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index):
        progress = index.data(ROLE)
        if progress is None:
            return super().paint(painter, option, index)
        style = option.widget.style()
        cell = type(option)(option)
        self.initStyleOption(cell, index)
        cell.text = ''
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, cell, painter, option.widget)
        bar = QStyleOptionProgressBar()
        bar.rect = option.rect.adjusted(6, 6, -6, -6)
        bar.palette = option.palette
        bar.minimum, bar.maximum, bar.progress = 0, 100, int(progress)
        bar.text, bar.textVisible = f'{int(progress)} %', True
        bar.textAlignment = Qt.AlignmentFlag.AlignCenter
        style.drawControl(QStyle.ControlElement.CE_ProgressBar, bar, painter, option.widget)


class SelectAllCheckBox(QCheckBox):
    """Keep the entire narrow header clickable, including around the indicator."""
    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.translate(self.rect().center())
        if self.hasFocus():
            painter.setPen(QPen(self.palette().text(), 1, Qt.PenStyle.DotLine))
            painter.drawRoundedRect(-11, -11, 22, 22, 3, 3)
        if not self.isEnabled():
            painter.setOpacity(0.5)
        red = QColor('#e34a4a' if self.underMouse() else '#cf3038')
        painter.setPen(QPen(red, 1.6))
        if self.checkState() != UNCHECKED:
            painter.setBrush(red)
        painter.drawRoundedRect(-7, -7, 14, 14, 2, 2)
        painter.setPen(QPen(QColor('white'), 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        if self.checkState() == CHECKED:
            painter.drawPolyline([QPoint(-4, 0), QPoint(-1, 3), QPoint(4, -3)])
        elif self.checkState() == Qt.CheckState.PartiallyChecked:
            painter.drawLine(-4, 0, 4, 0)
        painter.end()


class DownloadOrderTree(QTreeWidget):
    def __init__(self, move_download):
        super().__init__()
        self.move_download = move_download
        self.dragged_url = None
        self.check_press = None
        self.selection_press = None
        self.selection_end = None
        self.selection_start_offset = 0
        self.selection_base = set()
        self.selection_modifiers = Qt.KeyboardModifier.NoModifier
        self.selection_band = QRubberBand(QRubberBand.Shape.Rectangle, self.viewport())
        self.selection_scroll_timer = QTimer(self)
        self.selection_scroll_timer.setInterval(55)
        self.selection_scroll_timer.timeout.connect(self._scroll_selection_band)
        self.verticalScrollBar().valueChanged.connect(self._refresh_selection_band)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setUniformRowHeights(True)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setDropIndicatorShown(True)
        self.setDragDropOverwriteMode(False)

    def mousePressEvent(self, event):
        modifiers = event.modifiers()
        point = event.position().toPoint()
        self.check_press = None
        if (event.button() == Qt.MouseButton.LeftButton and self.columnAt(point.x()) == SELECTION
                and (item := self.itemAt(point)) is not None):
            # Clicking a checkbox must not clear other rows or open the editor.
            self.check_press = item
            event.accept()
            return
        if (event.button() == Qt.MouseButton.LeftButton
                and not modifiers & Qt.KeyboardModifier.ShiftModifier
                and (modifiers & Qt.KeyboardModifier.ControlModifier or not self.itemAt(event.position().toPoint()))):
            self.selection_press = QMouseEvent(event)
            self.selection_start_offset = self.verticalOffset()
            self.selection_base = (
                {item.data(0, ROLE) for item in self.selectedItems()}
                if modifiers & Qt.KeyboardModifier.ControlModifier else set())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.check_press is not None:
            event.accept()
            return
        if self.selection_press is None:
            super().mouseMoveEvent(event)
            return
        origin = self.selection_press.position().toPoint()
        point = event.position().toPoint()
        if self.selection_end is None and (point - origin).manhattanLength() < QApplication.startDragDistance():
            return
        self.selection_end = point
        self._refresh_selection_band()
        if self.hasAutoScroll() and self._selection_scroll_direction():
            if not self.selection_scroll_timer.isActive():
                self.selection_scroll_timer.start()
        else:
            self.selection_scroll_timer.stop()
        event.accept()

    def _refresh_selection_band(self):
        if self.selection_end is None:
            return
        viewport = self.viewport().rect()
        point = QPoint(max(viewport.left(), min(viewport.right(), self.selection_end.x())),
                       max(viewport.top(), min(viewport.bottom(), self.selection_end.y())))
        origin = self.selection_press.position().toPoint()
        origin.setY(origin.y() + self.selection_start_offset - self.verticalOffset())
        area = QRect(origin, point).normalized()
        self.selection_band.setGeometry(area.intersected(viewport))
        self.selection_band.show()
        selection = QItemSelection()
        for row in range(self.topLevelItemCount()):
            item = self.topLevelItem(row)
            if item.data(0, ROLE) in self.selection_base or self.visualItemRect(item).intersects(area):
                index = self.indexFromItem(item, 0)
                selection.select(index, index)
        flags = QItemSelectionModel.SelectionFlag
        self.selectionModel().select(selection, flags.ClearAndSelect | flags.Rows)

    def _selection_scroll_direction(self):
        if self.selection_end is None:
            return 0
        y = self.selection_end.y()
        margin = self.autoScrollMargin()
        if y < margin:
            return -1
        return 1 if y >= self.viewport().height() - margin else 0

    def _scroll_selection_band(self):
        bar = self.verticalScrollBar()
        previous = bar.value()
        bar.setValue(previous + self._selection_scroll_direction() * bar.singleStep())
        if bar.value() == previous:
            self.selection_scroll_timer.stop()

    def _finish_selection_band(self):
        self.selection_scroll_timer.stop()
        self.selection_end = None
        self.selection_band.hide()

    def mouseReleaseEvent(self, event):
        if self.check_press is not None and event.button() == Qt.MouseButton.LeftButton:
            item, self.check_press = self.check_press, None
            point = event.position().toPoint()
            if self.itemAt(point) is item and self.columnAt(point.x()) == SELECTION:
                item.setSelected(not item.isSelected())
            event.accept()
            return
        press, self.selection_press = self.selection_press, None
        if self.selection_end is not None:
            self._finish_selection_band()
            event.accept()
            return
        self.selection_modifiers = event.modifiers()
        try:
            if press is not None:
                super().mousePressEvent(press)
            super().mouseReleaseEvent(event)
        finally:
            self.selection_modifiers = Qt.KeyboardModifier.NoModifier

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.check_press = None
            self.selection_press = None
            self._finish_selection_band()
            self.clearSelection()
            event.accept()
        else:
            super().keyPressEvent(event)

    def startDrag(self, _actions):
        item = self.currentItem()
        if item is None or len(self.selectedItems()) > 1:
            return
        # The controller moves the row on drop. The default QTreeWidget drag can
        # also remove the source item after a MoveAction.
        drag = QDrag(self)
        drag.setMimeData(self.model().mimeData([self.indexFromItem(item, 0)]))
        rect = self.visualRect(self.indexFromItem(item, 0))
        drag.setPixmap(self.viewport().grab(rect))
        drag.setHotSpot(QPoint(16, rect.height() // 2))
        self.dragged_url = item.data(0, ROLE)
        try:
            drag.exec(Qt.DropAction.MoveAction)
        finally:
            self.dragged_url = None

    def dropEvent(self, event):
        if event.source() is not self or self.dragged_url is None:
            event.ignore()
            return
        source = next((i for i in range(self.topLevelItemCount())
                       if self.topLevelItem(i).data(0, ROLE) == self.dragged_url), None)
        if source is None:
            event.ignore()
            return
        point = event.position().toPoint()
        target = self.itemAt(point)
        destination = self.topLevelItemCount()
        if target is not None:
            destination = self.indexOfTopLevelItem(target)
            if point.y() >= self.visualItemRect(target).center().y():
                destination += 1
        if destination > source:
            destination -= 1
        self.move_download(self.dragged_url, destination)
        event.setDropAction(Qt.DropAction.MoveAction)
        event.accept()


class DefaultsSummaryButton(QToolButton):
    def minimumSizeHint(self):
        size = super().minimumSizeHint()
        size.setWidth(min(size.width(), 100))
        return size

    def paintEvent(self, _event):
        option = QStyleOptionToolButton()
        self.initStyleOption(option)
        metrics = self.fontMetrics()
        chrome_width = self.sizeHint().width() - metrics.horizontalAdvance(option.text)
        option.text = metrics.elidedText(option.text, Qt.TextElideMode.ElideRight,
                                         max(0, self.width() - chrome_width))
        QStylePainter(self).drawComplexControl(QStyle.ComplexControl.CC_ToolButton, option)


class DownloadStatusBar(QFrame):
    def __init__(self, window, rate_controls, shutdown_check):
        super().__init__(window)
        self.window = window
        self.rate_controls = rate_controls
        self.setObjectName('downloadStatusBar')
        bind_text(self, 'setAccessibleName', 'État global des téléchargements')
        layout = window._layout(self, kind=QHBoxLayout, spacing=0)
        layout.setContentsMargins(10, 3, 10, 3)
        layout.addStretch()
        self.defaults_button = DefaultsSummaryButton(self)
        self.defaults_button.setObjectName('downloadDefaultsButton')
        self.defaults_button.setAutoRaise(True)
        self.defaults_button.setFixedHeight(24)
        self.defaults_button.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.defaults_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        bind_text(self.defaults_button, 'setAccessibleName', 'Réglages par défaut…')
        self.defaults_button.clicked.connect(lambda: window.download_table.open_defaults())
        layout.addWidget(self.defaults_button)
        self.settings_divider = QFrame(self)
        self.settings_divider.setObjectName('downloadStatusDivider')
        self.settings_divider.setFixedSize(1, 16)
        layout.addWidget(self.settings_divider)
        self.rate_button = QToolButton(self)
        self.rate_button.setObjectName('downloadRateButton')
        self.rate_button.setAutoRaise(True)
        self.rate_button.setFixedHeight(24)
        self.rate_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        bind_text(self.rate_button, 'setAccessibleName', 'Limite de téléchargement')
        self.rate_button.clicked.connect(self.open_rate_controls)
        layout.addWidget(self.rate_button)
        self.speed = window._label(name='downloadStatusMetric')
        self.total = window._label(name='downloadStatusMetric')
        self.eta = window._label(name='downloadStatusMetric')
        for label, description in (
                (self.speed, 'Vitesse actuelle'),
                (self.total, 'Taille totale estimée des téléchargements programmés et terminés'),
                (self.eta, 'Temps restant estimé des transferts en cours et en attente')):
            bind_text(label, 'setAccessibleName', description)
            bind_text(label, 'setToolTip', description)
            layout.addWidget(label)
        layout.addWidget(shutdown_check)
        rate_controls.hide()
        window.apply_rate_button.clicked.connect(rate_controls.hide)
        window.unlimited_rate_button.clicked.connect(rate_controls.hide)
        self.refresh_defaults()
        self.refresh_rate_limit()
        self.refresh()

    def refresh_defaults(self):
        preset = self.window.download_defaults
        container, video, audio, subtitles = (preset[key] for key in ('container', 'video', 'audio', 'subtitles'))
        video_text = message({'auto': 'Vidéo auto', 'off': 'Aucune vidéo'}.get(video, f'{video}p'))
        video_codec = preset.get('video_codec', 'auto')
        if video != 'off' and video_codec != 'auto':
            codec_text = 'Compact' if video_codec == 'compact' else VIDEO_CODEC_CHOICES[video_codec]
            video_text = message('%1 · %2', video_text, message(codec_text))
        audio_text = {'original': 'Audio original', 'off': 'Aucun audio'}.get(audio)
        audio_summary = message(audio_text) if audio_text else message('Audio %1', audio.upper())
        if subtitles:
            codes = [message('VO') if code == 'original' else code.upper() for code in subtitles[:2]]
            caption = codes[0] if len(codes) == 1 else message('%1, %2', *codes)
            if len(subtitles) > 2:
                caption = message('%1 +%2', caption, len(subtitles) - 2)
            subtitle_summary = message('SRT %1', caption)
        else:
            subtitle_summary = message('Sans SRT')
        bind_text(self.defaults_button, 'setText', message('%1 · %2 · %3 · %4',
                  container, video_text, audio_summary, subtitle_summary))

        subtitle_names = ', '.join('Langue d’origine' if code == 'original' else language_name(code)
                                   for code in subtitles)
        details = message('Conteneur : %1\nVidéo : %2\nAudio : %3\nSous-titres : %4',
                          container, video_text,
                          message(audio_text or language_name(audio)), message(subtitle_names or 'Aucun'))
        bind_text(self.defaults_button, 'setToolTip', details)
        bind_text(self.defaults_button, 'setAccessibleDescription', details)

    def refresh_rate_limit(self):
        window = self.window
        value = window.rate_limit_spinbox
        unit = window.rate_unit_combo.currentSourceText()
        limit = (message('%1 %2', value.textFromValue(value.value()), message(unit))
                 if window.download_rate_bps else message('Illimité'))
        bind_text(self.rate_button, 'setText', limit)
        bind_text(self.rate_button, 'setToolTip', message('Régler la limite de vitesse (%1)', limit))
        bind_text(self.rate_button, 'setAccessibleDescription', limit)

    def open_rate_controls(self):
        popup = self.rate_controls
        popup.adjustSize()
        bar_top = self.mapToGlobal(QPoint(self.width(), 0))
        bounds = self.screen().availableGeometry()
        x = max(bounds.left(), min(bounds.right() - popup.width() + 1, bar_top.x() - popup.width() - 10))
        popup.move(x, max(bounds.top(), bar_top.y() - popup.height() - 4))
        popup.show()
        self.window.rate_limit_spinbox.setFocus()

    def refresh(self):
        speed, size, incomplete, eta = self.window._list_download_totals()
        total = message('%1 %2', '≥' if incomplete else '≈', message(human_size(size))) if size else '—'
        bind_text(self.speed, 'setText', message('↓ %1', message(human_size(speed) + '/s') if speed else '—'))
        bind_text(self.total, 'setText', message('Total %1', total))
        bind_text(self.eta, 'setText', message('Restant %1', remaining_time_label(eta) if eta else '—'))


class DownloadTable(QFrame):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.rows = {}
        self.checked_urls = set()
        self.preview_urls = {}
        self.stream_refresh_pending = False
        self.setObjectName('downloadTable')
        layout = window._layout(self, margins=12, spacing=7)
        self.toolbar = window._layout(None, kind=QHBoxLayout, spacing=5)
        layout.addLayout(self.toolbar)
        self.add_link_button = window._button('+ Ajouter un lien', window._new_link, 'primary')
        self.add_link_button.setProperty('listToolbarAction', True)
        self.toolbar.addWidget(self.add_link_button)
        self.play_button = window._button(
            'Démarrer / reprendre', self.start_or_resume,
            'listTransferAction', QStyle.StandardPixmap.SP_MediaPlay)
        self.pause_button = window._button(
            'Pause', lambda: window._pause_list_downloads(self.target_urls()),
            'listTransferAction', QStyle.StandardPixmap.SP_MediaPause)
        self.stop_button = window._button(
            'Arrêter', self.confirm_stop, 'listTransferAction', QStyle.StandardPixmap.SP_MediaStop)
        self.remove_button = window._button(
            'Supprimer', lambda: self.confirm_stop(remove=True),
            'listTransferAction', QStyle.StandardPixmap.SP_TrashIcon)
        for button in (self.play_button, self.pause_button, self.stop_button, self.remove_button):
            self.toolbar.addWidget(button)
        self.toolbar.addStretch()
        self.deselect = QToolButton(self)
        self.deselect.setObjectName('clearDownloadSelection')
        self.deselect.setAutoRaise(True)
        self.deselect.setFixedSize(24, 24)
        self.deselect.setText('×')
        self.deselect.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        bind_text(self.deselect, 'setToolTip', 'Désélectionner')
        bind_text(self.deselect, 'setAccessibleName', 'Désélectionner')
        self.deselect.clicked.connect(lambda: self.tree.clearSelection())
        self.toolbar.addWidget(self.deselect)
        self.toolbar.addWidget(window.pin_button)
        self.toolbar.addWidget(window.options_button)

        self.tree = DownloadOrderTree(window._move_download_list_item)
        self.tree.setObjectName('videoList')
        bind_text(self.tree, 'setAccessibleName', 'Téléchargements. Glissez une ligne pour changer son ordre. Les colonnes Vidéo, Audio et Sous-titres ouvrent les flux.')
        bind_text(self.tree, 'setHeaderLabels', ['Nom', 'Durée', 'Taille', 'État', 'Progression', 'Vitesse', 'Restant',
                                   'Vidéo', 'Audio', 'Sous-titres', ''])
        self.tree.setRootIsDecorated(False)
        self.tree.setItemsExpandable(False)
        self.tree.setIconSize(QSize(32, 18))
        self.tree.setAlternatingRowColors(True)
        self.tree.setExpandsOnDoubleClick(False)
        self.tree.setAllColumnsShowFocus(True)
        self.tree.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.tree.setItemDelegateForColumn(4, ProgressDelegate(self.tree))
        header = self.tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        try:
            title_width = int(window.preferences.value('download_title_column_width', 320))
        except (ValueError, TypeError):
            title_width = 320
        self.tree.setColumnWidth(0, max(header.minimumSectionSize(), min(4000, title_width)))
        for column, width in enumerate((63, 86, 126, 94, 73, 64, 137, 142, 133), 1):
            self.tree.setColumnWidth(column, width)
        for position, column in enumerate(STREAM_COLUMNS, 1):
            header.moveSection(header.visualIndex(column), position)
        header.moveSection(header.visualIndex(SELECTION), 0)
        header.setSectionResizeMode(SELECTION, QHeaderView.ResizeMode.Fixed)
        self.tree.setColumnWidth(SELECTION, 30)
        self.select_all = ui(SelectAllCheckBox(header.viewport()), toolTip='Tout sélectionner',
                             accessibleName='Tout sélectionner')
        self.select_all.clicked.connect(self.toggle_selection)
        header.geometriesChanged.connect(self.position_select_all)
        self.tree.horizontalScrollBar().valueChanged.connect(self.position_select_all)
        self.position_select_all()
        header.setStretchLastSection(True)
        header.sectionResized.connect(self.save_title_column_width)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.open_menu)
        self.tree.currentItemChanged.connect(self.select)
        self.tree.itemSelectionChanged.connect(self.refresh_actions)
        self.tree.itemChanged.connect(self.row_check_changed)
        self.tree.itemClicked.connect(self.open_stream_cell)
        self.tree.itemActivated.connect(self.open_stream_cell)
        layout.addWidget(self.tree, 1)
        self.empty = window._label(text='Ajoutez un lien YouTube pour commencer.', name='muted')
        layout.addWidget(self.empty)

        self.stream_popup = QFrame(self, Qt.WindowType.Popup)
        self.stream_popup.setObjectName('streamChoices')
        self.stream_popup.hide()
        popup_layout = window._layout(self.stream_popup, margins=6, spacing=0)
        self.stream_tree = QTreeWidget()
        self.stream_tree.setObjectName('videoList')
        bind_text(self.stream_tree, 'setHeaderLabels', ['Flux disponibles', 'Taille', 'État'])
        self.stream_tree.setIndentation(16)
        self.stream_tree.setRootIsDecorated(False)
        self.stream_tree.setItemsExpandable(False)
        self.stream_tree.setAlternatingRowColors(True)
        self.stream_tree.header().setStretchLastSection(False)
        self.stream_tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.stream_tree.setColumnWidth(1, 90)
        self.stream_tree.setColumnWidth(2, 106)
        self.stream_tree.itemChanged.connect(self.change_stream)
        popup_layout.addWidget(self.stream_tree)
        self.stream_url = None
        self.stream_kind = None
        self.stream_source = None
        self.completed_details_url = None

    def position_select_all(self):
        header = self.tree.header()
        self.select_all.setGeometry(header.sectionViewportPosition(SELECTION), 0,
                                    header.sectionSize(SELECTION) - 1, header.viewport().height() - 1)

    def row_check_changed(self, item, column):
        if column == SELECTION:
            item.setSelected(item.checkState(SELECTION) == CHECKED)

    def save_title_column_width(self, section, _previous, width):
        if section == 0:
            self.window.preferences.setValue('download_title_column_width', width)

    def selected_url(self):
        item = self.tree.currentItem()
        return item.data(0, ROLE) if item else None

    def selected_urls(self):
        return {item.data(0, ROLE) for item in self.tree.selectedItems()}

    def target_urls(self):
        selected = self.selected_urls()
        return tuple(url for url in self.window.download_list_order if url in selected)

    def toggle_selection(self, checked):
        if checked:
            self.tree.selectAll()
        else:
            self.tree.clearSelection()

    def start_or_resume(self):
        self.window._resume_list_downloads(self.target_urls(), include_analyzed=True)

    def refresh_actions(self):
        urls = self.target_urls()
        selected = set(urls)
        with QSignalBlocker(self.tree):
            for url in selected ^ self.checked_urls:
                if item := self.rows.get(url):
                    item.setCheckState(SELECTION, CHECKED if url in selected else UNCHECKED)
        self.checked_urls = selected
        count = len(urls)
        partial = 0 < count < len(self.rows)
        self.select_all.setEnabled(bool(self.rows))
        self.select_all.setTristate(partial)
        self.select_all.setCheckState(Qt.CheckState.PartiallyChecked if partial else CHECKED if count else UNCHECKED)
        label = '' if not count else '1 ligne sélectionnée' if count == 1 else message('%1 lignes sélectionnées', count)
        bind_text(self.select_all, 'setAccessibleDescription', label)
        bind_text(self.deselect, 'setAccessibleDescription', label)
        self.deselect.setVisible(bool(count))
        pause, resume, stop = self.window._list_transfer_actions(urls)
        self.play_button.setEnabled(resume)
        for button, text, targets in ((self.pause_button, 'Pause', pause), (self.stop_button, 'Arrêter', stop)):
            button.setEnabled(bool(targets))
            bind_text(button, 'setText', message('%1 (%2)', message(text), len(targets)) if len(targets) > 1 else text)
        self.remove_button.setEnabled(bool(count))

    def confirm_stop(self, *, remove=False, urls=None):
        if urls is None:
            urls = self.target_urls()
        if not remove:
            _, _, urls = self.window._list_transfer_actions(urls)
        if not urls:
            return
        title = 'Supprimer de la liste' if remove else 'Arrêter les téléchargements'
        if remove:
            question = ('Supprimer cette ligne de la liste ? Les fichiers sont conservés.' if len(urls) == 1 else
                        'Supprimer ces %1 lignes de la liste ? Les fichiers sont conservés.')
        else:
            question = ('Arrêter ce téléchargement ? Les liens et les fichiers sont conservés.' if len(urls) == 1 else
                        'Arrêter ces %1 téléchargements ? Les liens et les fichiers sont conservés.')
        answer = QMessageBox.question(self, tr(title), tr(question, len(urls)),
                                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                      QMessageBox.StandardButton.No)
        if answer == QMessageBox.StandardButton.Yes:
            self.window._stop_list_downloads(urls, remove=remove)

    def state(self, url, data, positions=None):
        w = self.window
        if url == w.active_queue_url and w.active_download_job:
            if w.download_pause_requested:
                return 'active', 'Mise en pause…'
            if w.cancel_requested:
                return 'active', 'Annulation…'
            if w.download_retry_pending:
                return 'retry', 'En pause / À reprendre'
            if w.download_verification_pending:
                return 'active', 'Vérification'
            if w.subtitle_retry_pending:
                return 'active', 'Sous-titres…' if w.download_thread else 'Sous-titres à reprendre'
            return 'active', 'En cours'
        if url in w.queued_downloads:
            if w.queued_downloads[url].get('paused'):
                return 'paused', 'En pause'
            position = positions[url] if positions is not None else list(w._runnable_download_urls()).index(url) + 1
            return 'waiting', f'En attente · {position}'
        if url in w.completed_downloads:
            record = w.completed_downloads[url]
            return 'done', 'Terminé · SRT manquants' if record.get('partial') else '✓ Terminé'
        if url in w.download_failures:
            return 'failed', 'Téléchargement échoué'
        if url in w.queue_analysis_errors:
            return 'ready', 'Analyse échouée'
        if url in (w.queue_analysis_url, w.active_analysis_key_url()) or (
                url == w.url_var.get().strip() and w._analysis_indicator_active):
            return 'ready', 'Analyse en cours…'
        return ('ready', 'Analysé') if data else ('ready', 'À préparer')

    def row_data(self, url):
        w = self.window
        job = w.queued_downloads.get(url)
        if url == w.active_queue_url and w.active_download_job:
            job = w.active_download_job
        data = w.tab_analysis_data.get((url, w.access_var.get()))
        if job and not data:
            data = job['data']
        if url in w.completed_downloads:
            data = w.completed_downloads[url]['data']
        elif not data:
            data = (w.download_failures.get(url, {}).get('job') or {}).get('data')
        return data or {}, job

    def analyzed_data(self, url):
        if url in self.rows and url not in self.window.queued_downloads:
            data, _ = self.row_data(url)
            if self.state(url, data) == ('ready', 'Analysé'):
                return data
        return None

    def refresh(self, order):
        w = self.window
        selected = self.selected_urls()
        positions = {url: i for i, url in enumerate(w._runnable_download_urls(), 1)}
        self.preview_urls.clear()
        with QSignalBlocker(self.tree):
            for url in self.rows.keys() - set(order):
                item = self.rows.pop(url)
                self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(item))
            previous = self.tree.currentItem()
            column = self.tree.currentColumn()
            for index, url in enumerate(order):
                item = self.rows.get(url)
                if item is None:
                    item = self.rows[url] = QTreeWidgetItem()
                    item.link_id = youtube_video_id(url)
                    item.setData(0, ROLE, url)
                    item.setCheckState(SELECTION, UNCHECKED)
                    item.setFlags((item.flags() | Qt.ItemFlag.ItemIsDragEnabled) & ~Qt.ItemFlag.ItemIsDropEnabled)
                    font = QFont(self.tree.font())
                    font.setWeight(QFont.Weight.DemiBold)
                    item.setFont(0, font)
                    self.tree.insertTopLevelItem(index, item)
                elif self.tree.topLevelItem(index) is not item:
                    self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(item))
                    self.tree.insertTopLevelItem(index, item)
                self.refresh_row(item, url, positions)
                self.preview_urls.setdefault(item.video_id, []).append(url)
            url = w.completed_selection or w.queue_view_url
            if item := self.rows.get(url):
                if item is not self.tree.currentItem():
                    self.tree.setCurrentItem(item, max(0, column) if previous is item else 0,
                                             QItemSelectionModel.SelectionFlag.NoUpdate)
            elif self.tree.currentItem() is not None:
                self.tree.setCurrentItem(None, 0, QItemSelectionModel.SelectionFlag.NoUpdate)
            current = self.selected_urls()
            for url in selected - current:
                if url in self.rows:
                    self.rows[url].setSelected(True)
            for url in current - selected:
                self.rows[url].setSelected(False)
        self.empty.setVisible(not order)
        self.refresh_actions()
        self.refresh_details()
        if self.stream_popup.isVisible():
            self.refresh_stream_popup()

    def refresh_previews(self, video_ids):
        with QSignalBlocker(self.tree):
            for video_id in video_ids:
                for url in self.preview_urls.get(video_id, ()):
                    data, job = self.row_data(url)
                    self.refresh_preview(self.rows[url], url, data, job)
        current = self.tree.currentItem()
        if current and current.video_id in video_ids:
            self.refresh_details()

    def refresh_preview(self, item, url, data, job):
        w = self.window
        video_id = item.video_id = data.get('id') or item.link_id
        title = data.get('title') or (job or {}).get('title') or w.tab_preview_titles.get(video_id)
        preview_key = (video_id, bool(data))
        if preview_key != getattr(item, 'preview_key', None):
            item.preview_key = preview_key
            if video_id and url not in w.completed_downloads:
                w._request_tab_preview(video_id, fetch_title=not title)
        if getattr(item, 'preview_title', False) != title:
            item.preview_title = title
            item.setText(0, title or url)
            bind_text(item, 'setToolTip', 0, message('%1\n%2\n%3', title or url, url,
                      message('Glissez la ligne pour changer sa position.')))
        content = w.thumbnail_cache.get(video_id)
        if getattr(item, 'thumbnail_content', False) is not content:
            item.thumbnail_content = content
            item.setIcon(0, QIcon(w._thumbnail_pixmap(content, QSize(32, 18))))

    def refresh_row(self, item, url, positions=None):
        w = self.window
        data, job = self.row_data(url)
        self.refresh_preview(item, url, data, job)
        state, label = self.state(url, data, positions)
        feedback = w._list_reanalysis_status(url)
        error = (w.download_failures.get(url, {}).get('error')
                 or w.completed_downloads.get(url, {}).get('subtitle_error'))
        # Background rows use published snapshots. The editor and active transfer
        # also read live controls, so they must always be painted from current values.
        live = w._list_can_configure(url) or state in ('active', 'retry')
        snapshot = (data, job, w.queue_tab_settings.get(url), w.completed_downloads.get(url),
                    state, label, feedback, error, self.palette().cacheKey())
        if not live and getattr(item, 'snapshot', None) == snapshot:
            return
        item.snapshot = None if live else snapshot
        duration = data.get('duration')
        bind_text(item, 'setText', 1, remaining_time_label(duration) if isinstance(duration, (int, float)) and duration > 0 else '—')
        streams = self.selected_streams(url, data, job) if data else None
        size = '—'
        if url in w.completed_downloads:
            size = w.completed_downloads[url].get('size') or '—'
        elif job:
            size = w._list_job_size(job)
        elif streams:
            mode, video, audios, subtitles = streams
            selection = select_formats(mode, video, audios, ','.join(subtitles))
            saved = w.queue_tab_settings.get(url, {})
            clip = w._clip_range() if w._list_can_configure(url) else clip_range(
                saved.get('settings', 'auto'), mode, saved.get('clip_start', ''), saved.get('clip_end', ''), duration)
            size = w._list_size(selection, mode, duration, clip, bool(subtitles))
        bind_text(item, 'setText', 2, size)
        bind_text(item, 'setToolTip', 2, size if size != '—' else '')
        bind_text(item, 'setText', 3, feedback if state == 'ready' and feedback else label)
        bind_text(item, 'setToolTip', 3, '\n'.join(filter(None, (label, feedback, error))))
        item.setData(3, ROLE, state)
        if state == 'done':
            color = '#6dd6a4' if self.palette().base().color().lightness() < 128 else '#167147'
            item.setForeground(3, QColor(color))
        elif state == 'failed':
            color = '#ff9e9e' if self.palette().base().color().lightness() < 128 else '#ad2727'
            item.setForeground(3, QColor(color))
        else:
            item.setData(3, Qt.ItemDataRole.ForegroundRole, None)
        self.refresh_stream_cells(item, streams)
        self.refresh_progress(item)

    def refresh_progress(self, item=None):
        w = self.window
        if item is None:
            item = self.rows.get(w.active_queue_url)
        if item is None:
            return
        state = item.data(3, ROLE)
        job = w.queued_downloads.get(item.data(0, ROLE), {})
        progress = 100 if state == 'done' else (
            w.download_progress_value if state in ('active', 'retry') else job.get('progress'))
        item.setData(4, ROLE, progress)
        bind_text(item, 'setText', 4, f'{int(progress)} %' if progress is not None else '—')
        speed = w.list_transfer_speed if state == 'active' else None
        eta = w.list_transfer_eta if state == 'active' else None
        bind_text(item, 'setText', 5, human_size(speed) + '/s' if speed else '—')
        bind_text(item, 'setText', 6, remaining_time_label(eta) if eta else '—')

    def open_stream_cell(self, item, column):
        kind = STREAM_COLUMNS.get(column)
        url = item.data(0, ROLE)
        if (not kind or not self.row_data(url)[0] or self.stream_popup.isVisible()
                or len(self.tree.selectedItems()) > 1
                or self.tree.selection_modifiers & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)):
            return
        self.tree.setCurrentItem(item, column)
        self.stream_url, self.stream_kind = url, kind
        self.stream_source = None
        bind_text(self.stream_tree, 'setAccessibleName', MEDIA_GROUPS[kind] + ' · flux disponibles')
        self.refresh_stream_popup()
        rect = self.tree.visualRect(self.tree.indexFromItem(item, column))
        viewport = self.tree.viewport()
        anchor = viewport.mapToGlobal(rect.bottomLeft())
        top = viewport.mapToGlobal(rect.topLeft())
        screen = self.tree.screen().availableGeometry()
        width = min(760, screen.width())
        count = 0
        iterator = QTreeWidgetItemIterator(self.stream_tree)
        while iterator.value():
            count += 1
            iterator += 1
        row_height = max(30, self.stream_tree.sizeHintForRow(0))
        height = min(430, (count + 1) * row_height + 20, screen.height())
        y = anchor.y() if anchor.y() + height <= screen.bottom() else top.y() - height
        self.stream_popup.setGeometry(min(anchor.x(), screen.right() - width + 1), max(screen.top(), y), width, height)
        self.stream_popup.show()
        self.stream_tree.setFocus()

    def refresh_stream_popup(self):
        url, kind = self.stream_url, self.stream_kind
        if url != self.selected_url() or url not in self.rows:
            self.stream_popup.hide()
            return
        data, job = self.row_data(url)
        if not data:
            self.stream_popup.hide()
            return
        with QSignalBlocker(self.stream_tree):
            if data is not self.stream_source:
                self.stream_tree.clear()
                group = self.stream_heading(self.stream_tree, MEDIA_GROUPS[kind], ('group', kind))
                self.populate_streams(group, kind, data)
                self.stream_tree.expandAll()
                self.stream_tree.scrollToTop()
                self.stream_source = data
            self.mark_streams(self.stream_tree.topLevelItem(0), url, data, job)

    def populate_streams(self, group, kind, data):
        if kind == 'subtitle':
            tracks = data.get('_saved_subtitle_tracks')
            if tracks is None:
                language, _, inferred = data.get('_saved_language_info') or original_language_info(data)
                tracks = subtitle_choices(data, None if inferred else language)
            for provenance, label in (('', 'Sous-titres publiés'), ('transcription auto', 'Transcriptions automatiques'),
                                      ('traduction auto', 'Traductions automatiques')):
                entries = [track for track in tracks if (track.get('kind') or '') == provenance]
                if entries:
                    heading = self.stream_heading(group, label)
                    for track in entries:
                        self.add_stream(heading, (kind, track['code']), track['label'], '—')
            return

        formats = sorted((fmt for fmt in data.get('formats') or () if fmt.get('format_id')),
                         key=lambda fmt: (-(fmt.get('height') or 0), -(audio_bitrate(fmt) or 0)))
        audio_sections = {'normal': [], 'automatic': []}
        for fmt in formats:
            height, video, audio = fmt.get('height'), fmt.get('vcodec'), fmt.get('acodec')
            if kind == 'video' and height and video not in (None, 'none'):
                label = f'{height}p · {codec_name(video)}'
                if fps := fmt.get('fps'):
                    label += f' · {fps:g} i/s'
                if fmt.get('dynamic_range') not in (None, 'SDR'):
                    label += f" · {fmt['dynamic_range']}"
                if audio not in (None, 'none'):
                    label += f' · audio {codec_name(audio)} inclus'
            elif kind == 'audio' and video == 'none' and audio not in (None, 'none'):
                label = f'{self.window._audio_language_label(fmt)} · {codec_name(audio)}'
                if rate := audio_bitrate(fmt):
                    label += f' · {rate:.0f} kbit/s'
            else:
                continue
            if ext := fmt.get('ext'):
                label += f' · {ext.upper()}'
            size = estimated_bytes(fmt, data.get('duration'))
            row = ((kind, str(fmt['format_id'])), label, f'≈ {human_size(size)}' if size else '—')
            if kind == 'video':
                self.add_stream(group, *row)
            else:
                section = 'automatic' if audio_content_type(fmt) == 'dubbed-auto' else 'normal'
                audio_sections[section].append(row)
        for section, label in (('normal', 'Pistes d’origine et doublages classiques'),
                               ('automatic', 'Doublages automatiques')):
            if audio_sections[section]:
                heading = self.stream_heading(group, label)
                for row in audio_sections[section]:
                    self.add_stream(heading, *row)

    def stream_heading(self, parent, label, key=None):
        item = QTreeWidgetItem(parent, [label])
        bind_text(item, 'setText', 0, label)
        font = QFont(self.stream_tree.font())
        font.setWeight(QFont.Weight.DemiBold)
        item.setFont(0, font)
        if key:
            item.setData(0, ROLE, key)
        return item

    @staticmethod
    def add_stream(parent, stream_key, label, size):
        item = QTreeWidgetItem(parent, [label, size])
        bind_text(item, 'setText', 0, label)
        bind_text(item, 'setText', 1, size)
        item.setData(0, ROLE, stream_key)
        bind_text(item, 'setToolTip', 0, label)

    def selected_streams(self, url, data, job):
        w = self.window
        record = w.completed_downloads.get(url)
        editing = not record and w._list_can_configure(url) and (not job or w.editing_queued_url == url)
        if editing:
            video, audios = w._list_selected_formats()
            mode = w.mode_var.get()
            subtitles = (w._selected_subtitle() or '').split(',')
        elif job and not record:
            selection = job['selection']
            video = selection.get('video')
            audios = selection.get('audios') or [selection.get('audio')]
            mode = job['request'][2]
            subtitles = (job['request'][4] or '').split(',')
        else:
            saved = w.queue_tab_settings.get(url, {})
            if not record and (not saved or 'list_defaults' in saved):
                return w._list_default_streams(data, saved.get('list_defaults', DEFAULT_FORMATS))
            mode = record.get('mode') if record else saved.get('mode')
            if record:
                selected_ids = set(record.get('formats', ()))
            else:
                selected_ids = set(saved.get('audio_ids', ())) if mode in ('video', 'audio') else set()
                if mode in ('video', 'video_only') and saved.get('video_id'):
                    selected_ids.add(saved['video_id'])
            selected = [fmt for fmt in data.get('formats') or () if str(fmt.get('format_id')) in selected_ids]
            video = next((fmt for fmt in selected if fmt.get('height')), None)
            audios = [fmt for fmt in selected if fmt.get('vcodec') == 'none']
            if record and not mode:
                mode = ('video' if video and (audios or video.get('acodec') not in (None, 'none'))
                        else 'video_only' if video else 'audio' if audios else 'subtitles')
            subtitles = (record or saved).get('subtitles', ()) if mode != 'audio' else ()
        return mode, video, [fmt for fmt in audios if fmt], list(dict.fromkeys(filter(None, subtitles)))

    def refresh_stream_cells(self, item, streams):
        if streams is None:
            labels = ('—', '—', '—')
        else:
            mode, video, audios, subtitles = streams
            video_label = f"{video['height']}p · {codec_name(video.get('vcodec'))}" if video else 'Aucune'
            if len(audios) > 1:
                audio_label = f'{len(audios)} pistes'
            elif audios:
                audio = audios[0]
                detail = 'Auto' if audio_content_type(audio) == 'dubbed-auto' else codec_name(audio.get('acodec'))
                audio_label = f"{language_name(audio.get('language'))} · {detail}"
            else:
                audio_label = 'Inclus' if mode == 'video' and video and video.get('acodec') not in (None, 'none') else 'Aucun'
            names = ['Original' if code == 'original' else language_name(code) for code in subtitles]
            subtitle_label = ('Aucun' if not names else ', '.join(names) if len(names) <= 2 else f'{len(names)} pistes')
            labels = video_label, audio_label, subtitle_label
        for column, label in zip(STREAM_COLUMNS, labels):
            bind_text(item, 'setText', column, label + ('  ▾' if streams else ''))
            bind_text(item, 'setToolTip', column, label + ('\nAfficher les flux' if streams else ''))

    def mark_streams(self, group, url, data, job):
        w = self.window
        mode, video, audios, subtitles = self.selected_streams(url, data, job)
        can_edit = w._list_can_configure(url)
        kind = self.stream_kind
        checked = (mode in ('video', 'video_only') if kind == 'video' else
                   mode in ('video', 'audio') if kind == 'audio' else bool(subtitles))
        can_toggle = can_edit and w._list_can_toggle_group(kind, not checked)
        self.mark_checkbox(group, checked, can_toggle)
        formats = {str(fmt.get('format_id')) for fmt in (video, *audios) if fmt}
        editable = w._list_editable_streams() if can_edit else set()
        selected_count = 0
        for leaf in self.stream_leaves(group):
            key = leaf.data(0, ROLE)
            chosen = key[1] in (subtitles if kind == 'subtitle' else formats)
            selected_count += chosen
            selectable = key in editable
            self.mark_checkbox(leaf, chosen, selectable)
            bind_text(leaf, 'setText', 2, 'Sélectionné' if chosen else 'Disponible')
            bind_text(leaf, 'setToolTip', 0, leaf.text(0) + ('\nNon sélectionnable avec les réglages actuels.'
                            if can_edit and not selectable and not chosen else ''))
        embedded = kind == 'audio' and checked and video and video.get('acodec') not in (None, 'none')
        bind_text(group, 'setText', 2, 'Audio intégré' if embedded and not selected_count else
                      '1 flux retenu' if selected_count == 1 else f'{selected_count} flux retenus' if selected_count else
                      'Aucun flux' if not group.childCount() else '')
        hint = group.text(0)
        if can_edit and kind == 'subtitle' and mode == 'audio':
            hint = 'Les SRT sont disponibles avec une vidéo ou seuls.'
        elif can_edit and kind == 'video' and checked and not can_toggle and subtitles:
            hint = 'Décochez Audio ou Sous-titres avant de retirer la vidéo.'
        bind_text(group, 'setToolTip', 0, hint)

    @staticmethod
    def mark_checkbox(item, checked, editable):
        item.setCheckState(0, CHECKED if checked else UNCHECKED)
        flags = item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable
        item.setFlags(flags | Qt.ItemFlag.ItemIsUserCheckable if editable else flags)

    @staticmethod
    def stream_leaves(group):
        for index in range(group.childCount()):
            child = group.child(index)
            if child.data(0, ROLE):
                yield child
            else:
                for leaf in range(child.childCount()):
                    yield child.child(leaf)

    def schedule_stream_refresh(self):
        if not self.stream_refresh_pending:
            self.stream_refresh_pending = True
            self.window.after_idle(self.refresh_stream_selection)

    def refresh_stream_selection(self):
        self.stream_refresh_pending = False
        with QSignalBlocker(self.tree):
            url = self.window.queue_view_url
            if url and (item := self.rows.get(url)) and item.data(3, ROLE) in ('ready', 'waiting', 'failed'):
                self.refresh_row(item, url)
        if self.stream_popup.isVisible():
            self.refresh_stream_popup()

    def open_defaults(self):
        dialog = FormatDefaultsDialog(self.window, self.window.download_defaults)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.window._save_format_defaults(dialog.choices())
        dialog.deleteLater()

    def change_stream(self, item, column):
        if column != 0 or not item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
            return
        key = item.data(0, ROLE)
        if not key:
            return
        url = self.stream_url
        checked = item.checkState(0) == CHECKED
        if key[0] == 'group':
            self.window._list_toggle_group(url, key[1], checked)
        else:
            self.window._list_choose_stream(url, key, checked)
        self.refresh_stream_selection()

    def select(self, item, _previous):
        if not item:
            return
        url = item.data(0, ROLE)
        w = self.window
        if url in w.completed_downloads:
            w.completed_selection = url
            self.refresh_details()
            self.schedule_stream_refresh()
            w._save_download_checkpoint()
        elif url != w.queue_view_url or w.completed_selection:
            w.completed_selection = None
            w._open_download_tab(url)

    def refresh_details(self):
        w = self.window
        completed_url = w.completed_selection
        record = w.completed_downloads.get(completed_url)
        w.list_detail_pane.setVisible(bool(record or w.queue_view_url or (not self.rows and w.analysis_data)))
        url = completed_url if record else w.queue_view_url
        item = self.rows.get(url)
        if item:
            data, _ = self.row_data(url)
            video_id, title = item.video_id, item.preview_title
            if record and completed_url != self.completed_details_url:
                w._request_tab_preview(video_id, fetch_title=False)
            _, state = self.state(url, data)
            if state == '✓ Terminé':
                state = 'Terminé'
            state = ' · '.join(filter(None, (state, w._list_reanalysis_status(url))))
            w._set_selected_video_identity(url, title or 'Vidéo en cours d’identification…', state,
                                           data, w.thumbnail_cache.get(video_id), placeholder=not title)
            w._log_video_identity(url, video_id, title, state)
        else:
            w._set_selected_video_identity('', '', '', {}, None)
        self.completed_details_url = completed_url if record else None
        w._update_list_details()

    def clear_completed(self, url):
        w = self.window
        if url not in w.completed_downloads or self.state(url, {})[0] != 'done':
            return
        w._forget_list_reanalysis(url)
        w.completed_downloads.pop(url, None)
        if w.completed_selection == url:
            w.completed_selection = None
        w._render_download_queue()
        w._save_download_checkpoint()

    def open_menu(self, position):
        menu = self.line_menu(self.tree.itemAt(position))
        menu.exec(self.tree.viewport().mapToGlobal(position))
        menu.deleteLater()

    def line_menu(self, item):
        w = self.window
        menu = QMenu(self)
        if item is None:
            menu.addAction(w.paste_video_link_action)
            return menu
        if item.isSelected() and len(self.tree.selectedItems()) > 1:
            return self.selection_menu(menu, self.target_urls())
        if not item.isSelected():
            self.tree.setCurrentItem(item)
        else:
            self.tree.setCurrentItem(item, 0, QItemSelectionModel.SelectionFlag.NoUpdate)
        url = item.data(0, ROLE)
        state = item.data(3, ROLE)
        if state == 'done':
            record = w.completed_downloads[url]
            add_translated(menu, 'addAction', 'Ouvrir le fichier', lambda: w._open_download_result(record)).setEnabled(bool(record['paths']))
            add_translated(menu, 'addAction', 'Afficher dans le dossier', lambda: w._reveal_download_result(record))
            if w._completed_subtitle_retry_request(url):
                add_translated(menu, 'addAction', 'Réessayer les sous-titres', lambda: w._retry_completed_subtitles(url))
            add_translated(menu, 'addAction', 'Préparer à nouveau', lambda: w._list_prepare_again(url))
            menu.addSeparator()
            self.add_reanalysis_action(menu, url)
            add_translated(menu, 'addAction', 'Retirer de la liste', lambda: self.clear_completed(url))
            return menu

        if state in ('active', 'retry'):
            for button, text in ((w.resume_download_button, 'Reprendre'), (w.cancel_button, 'Arrêter le téléchargement'),
                                 (w.pause_download_button, 'Mettre en pause'), (w.skip_download_button, 'Annuler la reprise')):
                if not button.isHidden():
                    add_translated(menu, 'addAction', text, button.click).setEnabled(button.isEnabled())
            if not w.open_download_button.isHidden():
                w.download_result_menu.setTitle('Fichiers obtenus')
                menu.addMenu(w.download_result_menu)
        else:
            if state == 'failed' and (job := w.download_failures[url]['job']):
                label = 'Réessayer les sous-titres' if job['request'][2] == 'subtitles' else 'Reprendre'
                add_translated(menu, 'addAction', label, lambda: w._retry_download(url))
            if state in ('ready', 'failed') or w.editing_queued_url == url:
                menu.addAction(w.download_button.text(), w.download_button.click).setEnabled(w.download_button.isEnabled())
            if state == 'waiting':
                if w._can_prioritize_download():
                    add_translated(menu, 'addAction', 'Télécharger en priorité', lambda: w._prioritize_list_download(url))
                add_translated(menu, 'addAction', 'Déprogrammer le téléchargement', lambda: w._remove_scheduled_download(url))
            elif state == 'paused':
                add_translated(menu, 'addAction', 'Reprendre', lambda: w._resume_list_downloads((url,)))
                add_translated(menu, 'addAction', 'Déprogrammer le téléchargement', lambda: w._remove_scheduled_download(url))
        if menu.actions():
            menu.addSeparator()
        if w._list_can_configure(url) and w.mode_var.get() != 'subtitles':
            self.add_container_menu(menu, url)
            add_translated(menu, 'addAction', 'Configurer l’extrait…', w._open_list_clip)
        self.add_reanalysis_action(menu, url)
        menu.addAction(w.analysis_diagnostic_action)
        add_translated(menu, 'addAction', 'Retirer de la liste', lambda: w._close_video_tab(url))
        menu.addAction(w.paste_video_link_action)
        return menu

    def selection_menu(self, menu, urls):
        w = self.window
        if any(self.analyzed_data(url) for url in urls):
            add_translated(menu, 'addAction', 'Ajouter à la file', lambda: w._queue_analyzed_selection(urls))
            menu.addSeparator()
        pause, resume, stop = w._list_transfer_actions(urls)
        for label, callback, enabled in (
                ('Démarrer / reprendre', lambda: w._resume_list_downloads(urls, include_analyzed=True), resume),
                ('Pause', lambda: w._pause_list_downloads(urls), bool(pause)),
                ('Arrêter', lambda: self.confirm_stop(urls=urls), bool(stop)),
                ('Supprimer', lambda: self.confirm_stop(urls=urls, remove=True), True)):
            add_translated(menu, 'addAction', label, callback).setEnabled(enabled)
        menu.addSeparator()
        add_translated(menu, 'addAction', 'Relancer l’analyse', lambda: self.reanalyze_selection(urls)).setEnabled(
            any(w._can_reanalyze_list_video(url) for url in urls))
        return menu

    def reanalyze_selection(self, urls):
        for url in urls:
            self.window._reanalyze_list_video(url)

    def add_reanalysis_action(self, menu, url):
        add_translated(menu, 'addAction', 'Relancer l’analyse', lambda: self.window._reanalyze_list_video(url)).setEnabled(
            self.window._can_reanalyze_list_video(url))

    def add_container_menu(self, menu, url):
        w = self.window
        forced = w.mode_var.get() in ('video', 'video_only') and bool(w._selected_subtitle())
        selected = 'MKV' if forced else w.container_var.get()
        choices = ui(QMenu(menu), title=f'Conteneur · {selected}')
        menu.addMenu(choices)
        if forced:
            add_translated(choices, 'addAction', 'MKV · sous-titres intégrés').setEnabled(False)
            return
        for index, option in enumerate(w.container_combo['values']):
            action = add_translated(choices, 'addAction', option, lambda _checked=False, i=index: w._list_set_container(i)
                                       if w.queue_view_url == url else None)
            action.setCheckable(True)
            action.setChecked(option == selected)
