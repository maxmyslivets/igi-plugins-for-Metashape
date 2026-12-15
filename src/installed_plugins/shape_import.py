from src.common.startup.initialization import ms, import_module


TOP_MENU = 'ИГИ'


def inject():
    from src.shape_import.shape_import import main
    ms.app.addMenuItem(TOP_MENU + "/" + "Взаимодействие с Autocad" + "/" + "Импорт фигур из Autocad", main)


import_module("Импорт фигур из Autocad", inject)
