import json
import subprocess
import sys
from itertools import chain

import Metashape as ms
from PySide2 import QtWidgets, QtCore

try:
    from pyautocad.api import Autocad
    from pyautocad import APoint, aDouble
except ImportError:
    subprocess.check_call([sys.executable, "-m", "pip", "install", "pyautocad"])
    from pyautocad.api import Autocad
    from pyautocad import APoint, aDouble


CRS_META_KEY = 'shape_transfer/crs'
LAYERS_META_KEY = 'shape_transfer/layers'
DEFAULT_LAYER = 'cad_shapes'
CAD_LAYER_PREFIX = '_Metashape_'


class LayersDialog(QtWidgets.QDialog):
    def __init__(self, group_labels, checked_labels, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Слои для переноса в Autocad")
        self.setMinimumWidth(420)
        self.setWindowFlags(self.windowFlags() | QtCore.Qt.WindowStaysOnTopHint)
        layout = QtWidgets.QVBoxLayout(self)

        layout.addWidget(QtWidgets.QLabel("Слои для переноса:"))
        self.layers_list = QtWidgets.QListWidget()
        for label in group_labels:
            item = QtWidgets.QListWidgetItem(label)
            item.setFlags(item.flags() | QtCore.Qt.ItemIsUserCheckable)
            item.setCheckState(QtCore.Qt.Checked if label in checked_labels else QtCore.Qt.Unchecked)
            self.layers_list.addItem(item)
        layout.addWidget(self.layers_list)

        buttons = QtWidgets.QDialogButtonBox()
        buttons.addButton("Перенести", QtWidgets.QDialogButtonBox.AcceptRole)
        buttons.addButton("Отмена", QtWidgets.QDialogButtonBox.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def get_checked_layers(self):
        items = [self.layers_list.item(i) for i in range(self.layers_list.count())]
        return [item.text() for item in items if item.checkState() == QtCore.Qt.Checked]


def cad_layer_name(group_label):
    return CAD_LAYER_PREFIX + group_label


def load_saved_crs(meta, default_crs):
    saved_crs_wkt = meta[CRS_META_KEY]
    if saved_crs_wkt is None:
        return default_crs
    return ms.CoordinateSystem(saved_crs_wkt)


def load_checked_layers(meta, group_labels):
    saved_layers_json = meta[LAYERS_META_KEY]
    if saved_layers_json is None:
        saved_layers = [DEFAULT_LAYER]
    else:
        saved_layers = json.loads(saved_layers_json)
    return [label for label in saved_layers if label in group_labels]


def transform_coords(coords, source_crs, target_crs):
    def transform(vertex):
        return ms.CoordinateSystem.transform(vertex, source_crs, target_crs)

    if coords and type(coords[0]) is list:
        return [[transform(vertex) for vertex in ring] for ring in coords]
    return [transform(vertex) for vertex in coords]


def main():

    print('Перенос фигур...')

    chunk = ms.app.document.chunk
    shapes_crs = chunk.shapes.crs
    meta = ms.app.document.meta
    group_labels = [group.label for group in chunk.shapes.groups]

    target_crs = ms.app.getCoordinateSystem(
        "Система координат для переноса в Autocad",
        load_saved_crs(meta, shapes_crs),
    )
    if target_crs is None:
        print('Перенос фигур отменен пользователем.')
        return

    app = QtWidgets.QApplication.instance()
    parent_window = app.activeWindow() if app else None
    dialog = LayersDialog(group_labels, load_checked_layers(meta, group_labels), parent=parent_window)
    if dialog.exec_() != QtWidgets.QDialog.Accepted:
        print('Перенос фигур отменен пользователем.')
        return

    selected_layers = dialog.get_checked_layers()
    if not selected_layers:
        ms.app.messageBox("Не выбран ни один слой для переноса.")
        return

    meta[CRS_META_KEY] = target_crs.wkt
    meta[LAYERS_META_KEY] = json.dumps(selected_layers, ensure_ascii=False)

    acad = Autocad()

    existing_layers = [l.name for l in list(acad.doc.Layers)]
    for group_label in selected_layers:
        if cad_layer_name(group_label) not in existing_layers:
            acad.doc.Layers.Add(cad_layer_name(group_label))

    shapes = [s for s in chunk.shapes.shapes if s.group.label in selected_layers]

    for shape in shapes:
        layer_name = cad_layer_name(shape.group.label)
        coords = transform_coords(shape.geometry.coordinates, shapes_crs, target_crs)
        if len(coords) == 1 and type(coords[0]) is not list:
            point = acad.model.AddPoint(APoint(coords[0].x, coords[0].y, coords[0].z))
            point.layer = layer_name
            label = acad.model.AddText(shape.label, APoint(coords[0].x+0.25, coords[0].y-0.25), 0.5)
            label.layer = layer_name
        elif len(coords) == 1 and type(coords[0]) is list:
            coords_tuple = tuple(chain.from_iterable([(vertex.x, vertex.y, vertex.z) for vertex in coords[0]]))
            polyline_vertex = aDouble(coords_tuple)
            polyline = acad.model.AddPolyline(polyline_vertex)
            polyline.layer = layer_name
        elif len(coords) > 1:
            coords_tuple = tuple(chain.from_iterable([(vertex.x, vertex.y, vertex.z) for vertex in coords]))
            polyline_vertex = aDouble(coords_tuple)
            polyline = acad.model.AddPolyline(polyline_vertex)
            polyline.layer = layer_name

    print(f'Успешно перенесено {len(shapes)} фигур.')
