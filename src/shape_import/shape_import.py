import math
import random
import subprocess
import sys

import Metashape as ms
from PySide2 import QtWidgets, QtCore

try:
    from pyautocad.api import Autocad
except ImportError:
    subprocess.check_call([sys.executable, "-m", "pip", "install", "pyautocad"])
    from pyautocad.api import Autocad


IMPORT_CRS_META_KEY = 'shape_import/crs'
USE_DEM_META_KEY = 'shape_import/use_dem'
GROUP_PREFIX = '_AutoCAD_'
CIRCLE_SEGMENTS = 72
BLOCK_LABEL = 'Block'

POLYLINE_TYPES = ('AcDbPolyline', 'AcDb2dPolyline', 'AcDb3dPolyline')


class ImportSettingsDialog(QtWidgets.QDialog):
    def __init__(self, use_dem=True, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Параметры импорта из Autocad")
        self.setWindowFlags(self.windowFlags() | QtCore.Qt.WindowStaysOnTopHint)
        layout = QtWidgets.QVBoxLayout(self)

        self.dem_checkbox = QtWidgets.QCheckBox("Назначать высоту по ЦММ (DEM)")
        self.dem_checkbox.setChecked(use_dem)
        layout.addWidget(self.dem_checkbox)

        buttons = QtWidgets.QDialogButtonBox()
        buttons.addButton("Импортировать", QtWidgets.QDialogButtonBox.AcceptRole)
        buttons.addButton("Отмена", QtWidgets.QDialogButtonBox.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def use_dem(self):
        return self.dem_checkbox.isChecked()


def load_saved_crs(meta, default_crs):
    saved_crs_wkt = meta[IMPORT_CRS_META_KEY]
    if saved_crs_wkt is None:
        return default_crs
    return ms.CoordinateSystem(saved_crs_wkt)


def load_use_dem(meta):
    saved_value = meta[USE_DEM_META_KEY]
    if saved_value is None:
        return True
    return saved_value == '1'


def get_selected_objects(acad):
    selection = acad.doc.PickfirstSelectionSet
    if selection.Count > 0:
        return [selection.Item(i) for i in range(selection.Count)]

    set_name = f"ShapeImportSet_{random.randint(1000, 9999)}"
    try:
        sset = acad.doc.SelectionSets.Add(set_name)
    except Exception:
        sset = acad.doc.SelectionSets.Item(set_name)
        sset.Clear()
    try:
        print("Выберите объекты в AutoCAD...")
        sset.SelectOnScreen()
        return [sset.Item(i) for i in range(sset.Count)]
    finally:
        try:
            sset.Delete()
        except Exception:
            pass


def to_xyz(point):
    return (point[0], point[1], point[2] if len(point) > 2 else 0.0)


def polyline_vertices(obj):
    coords = obj.Coordinates
    if obj.ObjectName == 'AcDb3dPolyline':
        return [(coords[i], coords[i + 1], coords[i + 2]) for i in range(0, len(coords) - 2, 3)]
    elevation = obj.Elevation
    return [(coords[i], coords[i + 1], elevation) for i in range(0, len(coords) - 1, 2)]


def read_object(obj):
    name = obj.ObjectName
    if name == 'AcDbCircle':
        center = obj.Center
        radius = obj.Radius
        vertices = [
            (center[0] + radius * math.cos(2 * math.pi * i / CIRCLE_SEGMENTS),
             center[1] + radius * math.sin(2 * math.pi * i / CIRCLE_SEGMENTS),
             center[2])
            for i in range(CIRCLE_SEGMENTS)
        ]
        return 'polygon', vertices, ''
    if name == 'AcDbLine':
        return 'line', [to_xyz(obj.StartPoint), to_xyz(obj.EndPoint)], ''
    if name in POLYLINE_TYPES:
        vertices = polyline_vertices(obj)
        if obj.Closed:
            if len(vertices) > 1 and vertices[0] == vertices[-1]:
                vertices = vertices[:-1]
            if len(vertices) >= 3:
                return 'polygon', vertices, ''
        return 'line', vertices, ''
    if name == 'AcDbPoint':
        return 'point', [to_xyz(obj.Coordinates)], ''
    if name == 'AcDbBlockReference':
        return 'point', [to_xyz(obj.InsertionPoint)], BLOCK_LABEL
    return None


def get_or_create_group(shapes, layer_name):
    label = GROUP_PREFIX + layer_name
    for group in shapes.groups:
        if group.label == label:
            return group
    group = shapes.addGroup()
    group.label = label
    return group


def transform_vertex(vertex, source_crs, target_crs):
    vector = ms.Vector(vertex)
    if source_crs.wkt == target_crs.wkt:
        return vector
    return ms.CoordinateSystem.transform(vector, source_crs, target_crs)


def dem_height(vertex, elevation, shapes_crs):
    dem_crs = elevation.crs
    if dem_crs is None:
        point = ms.Vector([vertex.x, vertex.y, vertex.z])
        if elevation.projection is not None and shapes_crs is not None:
            point = ms.OrthoProjection.transform(point, shapes_crs, elevation.projection)
        try:
            z = elevation.altitude(ms.Vector([point.x, point.y]))
        except Exception:
            z = None
        if z is None:
            return vertex
        return ms.Vector([vertex.x, vertex.y, z])

    horizontal = ms.CoordinateSystem.transform(
        ms.Vector([vertex.x, vertex.y]), shapes_crs, dem_crs)
    try:
        z = elevation.altitude(ms.Vector([horizontal.x, horizontal.y]))
    except Exception:
        z = None
    if z is None:
        return vertex

    # Пересчёт высоты из вертикальной системы ЦММ в вертикальную систему слоя
    # фигур (учитывает геоид/квазигеоид, если он задан в системе координат).
    try:
        converted = ms.CoordinateSystem.transform(
            ms.Vector([horizontal.x, horizontal.y, z]), dem_crs, shapes_crs)
        z = converted.z
    except Exception as e:
        print(f'Не удалось пересчитать высоту по геоиду: {e}')
    return ms.Vector([vertex.x, vertex.y, z])


def add_shape(shapes, group, kind, vertices, label):
    shape = shapes.addShape()
    if label:
        shape.label = label
    shape.group = group
    if kind == 'point':
        shape.geometry = ms.Geometry.Point(vertices[0])
    elif kind == 'line':
        shape.geometry = ms.Geometry.LineString(vertices)
    else:
        shape.geometry = ms.Geometry.Polygon(vertices)


def main():
    print('Импорт фигур из Autocad...')

    chunk = ms.app.document.chunk
    if not chunk:
        ms.app.messageBox("Нет активного Chunk.")
        return

    if chunk.shapes is None:
        chunk.shapes = ms.Shapes()
        chunk.shapes.crs = chunk.crs
    shapes = chunk.shapes
    meta = ms.app.document.meta

    source_crs = ms.app.getCoordinateSystem(
        "Система координат чертежа Autocad",
        load_saved_crs(meta, shapes.crs or chunk.crs),
    )
    if source_crs is None:
        print('Импорт фигур отменен пользователем.')
        return
    meta[IMPORT_CRS_META_KEY] = source_crs.wkt

    app = QtWidgets.QApplication.instance()
    parent_window = app.activeWindow() if app else None
    dialog = ImportSettingsDialog(load_use_dem(meta), parent=parent_window)
    if dialog.exec_() != QtWidgets.QDialog.Accepted:
        print('Импорт фигур отменен пользователем.')
        return
    use_dem = dialog.use_dem()
    meta[USE_DEM_META_KEY] = '1' if use_dem else '0'

    target_crs = shapes.crs
    if target_crs is None:
        shapes.crs = source_crs
        target_crs = source_crs
    target_crs.setContext(ms.app.document)

    acad = Autocad()
    objects = get_selected_objects(acad)
    if not objects:
        ms.app.messageBox("В AutoCAD не выбрано ни одного объекта.")
        return

    elevation = chunk.elevation if use_dem else None
    if elevation is not None and elevation.crs is not None:
        elevation.crs.setContext(ms.app.document)
    elif use_dem:
        print('ЦММ отсутствует, используется высота из Autocad.')

    imported = 0
    for obj in objects:
        try:
            geometry = read_object(obj)
            layer_name = obj.Layer
        except Exception as e:
            print(f'Не удалось прочитать объект {obj.ObjectName}: {e}')
            continue
        if geometry is None:
            print(f'Объект {obj.ObjectName} не поддерживается.')
            continue
        kind, vertices, label = geometry
        group = get_or_create_group(shapes, layer_name)
        vectors = [transform_vertex(vertex, source_crs, target_crs) for vertex in vertices]
        if elevation is not None:
            vectors = [dem_height(vertex, elevation, target_crs) for vertex in vectors]
        add_shape(shapes, group, kind, vectors, label)
        imported += 1

    ms.app.update()
    print(f'Импортировано фигур из Autocad: {imported}.')
