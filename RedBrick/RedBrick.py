"""Offline editor for the local checkout exported by the RedBrick PWA."""

import qt
import slicer
import vtkSegmentationCorePython as vtkSegmentationCore
from slicer.ScriptedLoadableModule import (
    ScriptedLoadableModule,
    ScriptedLoadableModuleWidget,
)


class RedBrick(ScriptedLoadableModule):
    def __init__(self, parent):
        super().__init__(parent)
        self.parent.title = "RedBrick"
        self.parent.categories = ["Segmentation"]
        self.parent.dependencies = ["Segmentations", "DICOM"]
        self.parent.contributors = ["RedBrick AI"]
        self.parent.helpText = (
            '<p><a href="https://www.redbrickai.com/">RedBrick AI</a> is a '
            "web-based medical image annotation platform for task management, "
            "labeling taxonomies, and annotation review.</p>"
            "<p>This extension lets RedBrick annotators use Slicer's Segment Editor "
            "and 3D views to create or refine exported labels locally. Choose your "
            "workspace folder and task, edit, and export. Return to RedBrick to "
            "import, review, and submit. Access to a RedBrick project is required "
            "for that workflow; the extension itself has no login or network calls.</p>"
            '<p><a href="https://github.com/redbrick-ai/SlicerRedBrick#workflow">'
            'Extension workflow</a> | <a href="https://docs.redbrickai.com/">'
            "RedBrick documentation</a></p>"
        )
        self.parent.acknowledgementText = ""


class SlicerCloseEventFilter(qt.QObject):
    def __init__(self, parent, widget):
        super().__init__(parent)
        self.widget = widget
        self.confirming = False

    def eventFilter(self, watched, event):
        if event.type() != qt.QEvent.Close or self.widget._cleaned:
            return False
        if self.confirming:
            event.ignore()
            return True
        self.confirming = True
        try:
            if not self.widget.confirmLeaveTask(closingSlicer=True):
                event.ignore()
                return True
        except Exception as error:
            self.widget.status.setText("Could not close safely: " + str(error))
            event.ignore()
            return True
        finally:
            self.confirming = False
        # Keep the task intact until Slicer actually exits: its own close dialog
        # may still be canceled after this filter allows the close event through.
        return False


class RedBrickWidget(ScriptedLoadableModuleWidget):
    def setup(self):
        super().setup()
        self.checkout = None
        self.taskEntries = []
        self.openTaskPath = None
        self._opening = False
        self._workspaceMessage = None
        self._labelObservers = []
        self._hasUnsavedChanges = False
        self._checkingLabels = False
        self.labelChangeTimer = qt.QTimer()
        self.labelChangeTimer.setSingleShot(True)
        self.labelChangeTimer.connect("timeout()", self.updateUnsavedChanges)
        self._cleaned = False
        instructions = qt.QLabel(
            "1. Choose View in external editor in RedBrick.\n"
            "2. Choose that workspace folder below, then select a task.\n"
            "3. Export, then return to RedBrick to import, review, and submit."
        )
        instructions.setWordWrap(True)
        self.layout.addWidget(instructions)
        workspaceRow = qt.QHBoxLayout()
        self.workspacePath = qt.QLineEdit()
        self.workspacePath.setReadOnly(True)
        self.workspacePath.setPlaceholderText("RedBrick workspace folder")
        self.workspaceButton = qt.QPushButton("Choose workspace…")
        workspaceRow.addWidget(self.workspacePath)
        workspaceRow.addWidget(self.workspaceButton)
        self.layout.addLayout(workspaceRow)
        taskRow = qt.QHBoxLayout()
        self.tasks = qt.QComboBox()
        self.tasks.setToolTip("Tasks exported into the selected workspace")
        self.tasks.addItem("Select a task…")
        taskRow.addWidget(self.tasks, 1)
        self.layout.addLayout(taskRow)
        self.title = qt.QLabel("No task open")
        self.title.setTextFormat(qt.Qt.PlainText)
        self.title.setWordWrap(True)
        self.layout.addWidget(self.title)
        self.series = qt.QComboBox()
        self.layout.addWidget(self.series)
        actions = qt.QHBoxLayout()
        self.exportButton = qt.QPushButton("Export")
        self.closeButton = qt.QPushButton("Close")
        actions.addWidget(self.closeButton)
        actions.addWidget(self.exportButton)
        self.layout.addLayout(actions)
        classRow = qt.QHBoxLayout()
        self.classes = qt.QComboBox()
        self.classes.setEditable(True)
        self.classes.setInsertPolicy(qt.QComboBox.NoInsert)
        self.classes.lineEdit().setPlaceholderText("Type to find a class…")
        self.classes.completer().setCompletionMode(qt.QCompleter.PopupCompletion)
        self.classes.completer().setCaseSensitivity(qt.Qt.CaseInsensitive)
        self.classes.completer().setFilterMode(qt.Qt.MatchContains)
        self.addButton = qt.QPushButton("Create label")
        classRow.addWidget(self.classes)
        classRow.addWidget(self.addButton)
        self.layout.addLayout(classRow)
        self.editor = slicer.qMRMLSegmentEditorWidget()
        self.editor.setMRMLScene(slicer.mrmlScene)
        self.editorNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLSegmentEditorNode")
        self.editor.setMRMLSegmentEditorNode(self.editorNode)
        self.editor.setSegmentationNodeSelectorVisible(False)
        self.editor.setSourceVolumeNodeSelectorVisible(False)
        # Labels must be created through the taxonomy controls so every segment
        # has the class mapping required by RedBrick's importer.
        slicer.util.findChild(self.editor, "AddSegmentButton").hide()
        # Each voxel belongs to one exported label. The checkout importer has no
        # representation for newly created overlap groups.
        self.editorNode.SetOverwriteMode(
            slicer.vtkMRMLSegmentEditorNode.OverwriteAllSegments
        )
        self.layout.addWidget(self.editor)
        self.status = qt.QLabel(
            "Choose a class from your taxonomy to create a segment."
        )
        self.status.setWordWrap(True)
        self.layout.addWidget(self.status)
        self.layout.addStretch(1)
        self.workspaceButton.connect("clicked()", self.onWorkspace)
        self.tasks.connect("activated(int)", self.onTaskSelected)
        self.closeButton.connect("clicked()", self.onClose)
        self.exportButton.connect("clicked()", self.onExport)
        self.addButton.connect("clicked()", self.onAdd)
        self.classes.connect("editTextChanged(QString)", self.onClassSearchChanged)
        self.series.connect("currentIndexChanged(int)", self.onSeriesChanged)
        self.updateControls()
        self.workspaceTimer = qt.QTimer()
        self.workspaceTimer.setInterval(2000)
        self.workspaceTimer.connect("timeout()", self.refreshTasks)
        self.workspaceTimer.start()
        self.backupTimer = qt.QTimer()
        self.backupTimer.setInterval(15000)
        self.backupTimer.connect("timeout()", self.backupLabels)
        self.backupTimer.start()
        savedWorkspace = qt.QSettings().value("RedBrick/workspaceFolder", "")
        if savedWorkspace:
            self.workspacePath.setText(str(savedWorkspace))
            self.refreshTasks()
        self.mainWindow = slicer.util.mainWindow()
        self.closeEventFilter = None
        if self.mainWindow:
            self.closeEventFilter = SlicerCloseEventFilter(self.mainWindow, self)
            self.mainWindow.installEventFilter(self.closeEventFilter)

    def updateControls(self):
        self.tasks.setEnabled(bool(self.taskEntries))
        active = self.checkout is not None
        taskName = (
            self.checkout.task.get("taskName") or "RedBrick checkout"
            if active
            else "No task open"
        )
        if active and self._hasUnsavedChanges:
            taskName += " — Unsaved changes"
        self.title.setText(taskName)
        index = self.series.currentIndex
        editable = (
            active
            and 0 <= index < len(self.checkout.series)
            and (self.checkout.series[index]["segmentation"] is not None)
        )
        self.series.setEnabled(active)
        self.closeButton.setEnabled(active)
        self.editor.setEnabled(editable)
        self.classes.setEnabled(editable and bool(self.checkout.classes))
        self.addButton.setEnabled(
            editable
            and self.classes.findText(self.classes.currentText, qt.Qt.MatchExactly) >= 0
        )
        self.exportButton.setEnabled(
            active
            and self._hasUnsavedChanges
            and any(state["segmentation"] is not None for state in self.checkout.series)
        )

    def onLabelsChanged(self, caller, event):
        # Let the edit finish before reading masks (including new label mappings).
        if not self._checkingLabels and not self._cleaned:
            self.labelChangeTimer.start(0)

    def backupLabels(self):
        if self._cleaned or self._opening or not self.checkout:
            return
        try:
            if self.checkout.has_unsaved_changes():
                self.checkout.backup()
        except Exception as error:
            self.status.setText("Could not back up labels: " + str(error))

    def clearRecovery(self):
        try:
            self.checkout.clear_recovery()
        except Exception as error:
            self.status.setText("Could not remove recovery backup: " + str(error))

    def updateUnsavedChanges(self):
        self.labelChangeTimer.stop()
        self._checkingLabels = True
        try:
            self._hasUnsavedChanges = bool(
                self.checkout and self.checkout.has_unsaved_changes()
            )
        finally:
            self._checkingLabels = False
        self.updateControls()

    def selectOpenTask(self):
        index = next(
            (
                i + 1
                for i, task in enumerate(self.taskEntries)
                if task["path"] == self.openTaskPath
            ),
            0,
        )
        self.tasks.setCurrentIndex(index)

    def onTaskSelected(self, index):
        if self._opening:
            return
        if index <= 0:
            self.selectOpenTask()
            return
        self._opening = True
        try:
            self.onOpen()
        finally:
            self._opening = False
            self.selectOpenTask()
            self.updateControls()

    def onWorkspace(self):
        path = qt.QFileDialog.getExistingDirectory(
            self.parent, "Choose RedBrick workspace folder", self.workspacePath.text
        )
        if not path:
            return
        self.workspacePath.setText(path)
        qt.QSettings().setValue("RedBrick/workspaceFolder", path)
        self.refreshTasks()

    def refreshTasks(self):
        from RedBrickLib.annotations import discover_checkouts

        if self._cleaned or self._opening or not self.workspacePath.text:
            return
        try:
            entries, skipped = discover_checkouts(self.workspacePath.text)
        except Exception as error:
            entries, skipped = [], 0
            message = "Could not read workspace: " + str(error)
        else:
            message = (
                "Select a task to open it. New exports appear automatically."
                if entries
                else "No exported tasks found. Export a task from RedBrick into this workspace."
            )
            if skipped:
                message += " Skipped %d unreadable task folder(s)." % skipped
        # Only rebuild when tasks change. Read task metadata, never images.
        if entries != self.taskEntries:
            self.taskEntries = entries
            self.tasks.blockSignals(True)
            self.tasks.clear()
            self.tasks.addItem("Select a task…")
            names = [task["name"] for task in entries]
            for task in entries:
                label = task["name"]
                if names.count(label) > 1:
                    label += " — " + task["folder"]
                self.tasks.addItem(label)
            self.selectOpenTask()
            self.tasks.blockSignals(False)
        if not self.checkout and message != self._workspaceMessage:
            self.status.setText(message)
        self._workspaceMessage = message
        self.updateControls()

    def onOpen(self):
        index = self.tasks.currentIndex - 1
        if not 0 <= index < len(self.taskEntries):
            return
        path = self.taskEntries[index]["path"]
        if self.checkout and path == self.openTaskPath:
            return
        if self.checkout and not self.onClose():
            return
        try:
            self.openCheckout(path)
        except Exception as error:
            self.status.setText("Could not open checkout: " + str(error))
        self.updateControls()

    def openCheckout(self, path):
        from RedBrickLib.scene import CheckoutScene

        if self.checkout:
            raise ValueError("Close the current checkout first")
        self.checkout = CheckoutScene(path)
        recoveryError = None
        if self.checkout.recovery_path.is_file():
            if slicer.util.confirmYesNoDisplay(
                "Recover locally backed-up label changes for this task? "
                "Choose No to discard the recovery backup."
            ):
                try:
                    self.checkout.restore_recovery()
                except Exception as error:
                    recoveryError = "Could not recover labels: " + str(error)
            else:
                self.clearRecovery()
        self._hasUnsavedChanges = self.checkout.has_unsaved_changes()
        for state in self.checkout.series:
            if state["segmentation"] is None:
                continue
            segmentation = state["segmentation"].GetSegmentation()
            for event in (
                vtkSegmentationCore.vtkSegmentation.SegmentAdded,
                vtkSegmentationCore.vtkSegmentation.SegmentRemoved,
                vtkSegmentationCore.vtkSegmentation.SegmentModified,
                vtkSegmentationCore.vtkSegmentation.SourceRepresentationModified,
            ):
                tag = segmentation.AddObserver(event, self.onLabelsChanged)
                self._labelObservers.append((segmentation, tag))
        self.openTaskPath = str(path)
        self.classes.clear()
        for obj in self.checkout.classes:
            color = qt.QColor("#" + (obj.get("color") or "55aaff").lstrip("#"))
            if not color.isValid():
                color = qt.QColor("#55aaff")
            swatch = qt.QPixmap(16, 16)
            swatch.fill(color)
            painter = qt.QPainter(swatch)
            painter.setPen(qt.QColor("#808080"))
            painter.drawRect(0, 0, 15, 15)
            painter.end()
            self.classes.addItem(
                qt.QIcon(swatch),
                " / ".join([*(obj.get("parents") or []), obj["category"]]),
            )
        for state in self.checkout.series:
            self.series.addItem(state["entry"]["seriesName"])
        self.onSeriesChanged(0)
        self.updateControls()
        if recoveryError:
            self.status.setText(recoveryError)

    def onSeriesChanged(self, index):
        if not self.checkout or not 0 <= index < len(self.checkout.series):
            return
        state = self.checkout.series[index]
        for series in self.checkout.series:
            if series["segmentation"]:
                series["segmentation"].GetDisplayNode().SetVisibility(series is state)
        self.editor.setSourceVolumeNode(None)
        self.editor.setSegmentationNode(state["segmentation"])
        if state["segmentation"]:
            self.editor.setSourceVolumeNode(state["volume"])
        slicer.util.setSliceViewerLayers(background=state["volume"], label=None)
        if slicer.app.layoutManager():
            slicer.util.resetSliceViews()
        self.status.setText(
            "Choose a taxonomy class to create a label, or edit existing labels. Export saves locally."
        )
        self.updateControls()

    def onClassSearchChanged(self, text):
        self.updateControls()

    def onAdd(self):
        classIndex = self.classes.findText(self.classes.currentText, qt.Qt.MatchExactly)
        if not self.checkout or classIndex < 0:
            return
        try:
            index = self.series.currentIndex
            segment_id = self.checkout.add_label(
                index, self.checkout.classes[classIndex]
            )
            self.onSeriesChanged(index)
            self.editor.setCurrentSegmentID(segment_id)
        except Exception as error:
            self.status.setText("Could not create label: " + str(error))

    def onExport(self):
        if not self.checkout:
            return False
        try:
            count = self.checkout.export()
            self.status.setText(
                "Exported %d label map(s). Return to RedBrick, choose Import changes, "
                "review the labels, and submit there." % count
            )
        except Exception as error:
            self.status.setText("Could not export: " + str(error))
            self.updateUnsavedChanges()
            return False
        self.updateUnsavedChanges()
        self.clearRecovery()
        return True

    def onClose(self):
        if not self.confirmLeaveTask():
            return False
        self.clearCheckout()
        return True

    def confirmLeaveTask(self, closingSlicer=False):
        if self.checkout and self.checkout.has_unsaved_changes():
            dialog = qt.QMessageBox(self.mainWindow if closingSlicer else self.parent)
            dialog.setWindowTitle("Unsaved label changes")
            dialog.setIcon(qt.QMessageBox.Warning)
            dialog.setText(
                "Export your label changes before closing Slicer?"
                if closingSlicer
                else "Export your label changes before leaving this task?"
            )
            dialog.setInformativeText(
                "Export saves your changes locally. Discard closes without saving."
            )
            exportButton = dialog.addButton("Export", qt.QMessageBox.AcceptRole)
            discardButton = dialog.addButton("Discard", qt.QMessageBox.DestructiveRole)
            cancelButton = dialog.addButton("Cancel", qt.QMessageBox.RejectRole)
            dialog.setDefaultButton(exportButton)
            dialog.setEscapeButton(cancelButton)
            dialog.exec_()
            choice = dialog.clickedButton()
            dialog.deleteLater()
            if choice == exportButton:
                if not self.onExport():
                    return False
            elif choice != discardButton:
                return False
            else:
                self.clearRecovery()
        return True

    def clearCheckout(self):
        self.labelChangeTimer.stop()
        for node, tag in self._labelObservers:
            node.RemoveObserver(tag)
        self._labelObservers.clear()
        self._hasUnsavedChanges = False
        self.editor.setSourceVolumeNode(None)
        self.editor.setSegmentationNode(None)
        if self.checkout:
            self.checkout.close()
        self.checkout = None
        self.openTaskPath = None
        self.selectOpenTask()
        self.series.clear()
        self.classes.clear()
        self.updateControls()

    def cleanup(self):
        if self._cleaned:
            return
        self._cleaned = True
        self.backupTimer.stop()
        self.backupTimer.disconnect("timeout()", self.backupLabels)
        self.backupTimer.deleteLater()
        if self.closeEventFilter:
            self.mainWindow.removeEventFilter(self.closeEventFilter)
            self.closeEventFilter.widget = None
            self.closeEventFilter.deleteLater()
            self.closeEventFilter = None
        self.workspaceTimer.stop()
        self.workspaceTimer.disconnect("timeout()", self.refreshTasks)
        self.workspaceTimer.deleteLater()
        self.clearCheckout()
        self.labelChangeTimer.disconnect("timeout()", self.updateUnsavedChanges)
        self.labelChangeTimer.deleteLater()
        self.editor.setMRMLSegmentEditorNode(None)
        self.editor.setMRMLScene(None)
        slicer.mrmlScene.RemoveNode(self.editorNode)
        self.editorNode = None
        self.editor.deleteLater()
