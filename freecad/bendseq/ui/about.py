"""Small, on-demand add-on information dialog; no simulator dependency."""


class AboutCommand:
    def IsActive(self):
        return True

    def Activated(self):
        from html import escape
        from xml.etree import ElementTree as ET

        import FreeCADGui
        from PySide import QtCore, QtWidgets

        from freecad.bendseq import __version__
        from freecad.bendseq.paths import REPOSITORY
        from freecad.bendseq.ui.localization import tr

        manifest = ET.parse(REPOSITORY / "package.xml").getroot()
        name = manifest.findtext("{*}name")
        url = manifest.findtext("{*}url[@type='repository']")

        dialog = QtWidgets.QDialog(FreeCADGui.getMainWindow())
        dialog.setObjectName("SMBS_AboutDialog")
        dialog.setWindowTitle(tr("about_bendseq"))
        layout = QtWidgets.QVBoxLayout(dialog)
        details = QtWidgets.QLabel(dialog)
        details.setTextFormat(QtCore.Qt.RichText)
        details.setTextInteractionFlags(QtCore.Qt.TextBrowserInteraction)
        details.setOpenExternalLinks(True)
        details.setText(
            f'<h3>{escape(name)}</h3>'
            f'<p>{escape(tr("about_version", version=__version__))}</p>'
            f'<p><a href="{escape(url, quote=True)}">GitHub</a></p>'
        )
        layout.addWidget(details)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Close, dialog)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        from .pressbrake_theme import layout_spacing, theme_surface
        layout_spacing(layout)
        theme_surface(dialog)
        try:
            (getattr(dialog, "exec", None) or dialog.exec_)()
        finally:
            dialog.deleteLater()
