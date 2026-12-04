' Opens the shared Structura launcher without a console window.
Option Explicit

Dim files, project, python, script, shell
Set files = CreateObject("Scripting.FileSystemObject")
project = files.GetParentFolderName(WScript.ScriptFullName)
python = files.BuildPath(project, ".venv\Scripts\pythonw.exe")
script = files.BuildPath(project, "scripts\launch_structura.py")

If Not files.FileExists(python) Or Not files.FileExists(script) Then
    MsgBox "Le lanceur ou l'environnement Python de Structura est introuvable.", vbCritical, "Structura"
    WScript.Quit 1
End If

Set shell = CreateObject("WScript.Shell")
shell.CurrentDirectory = project
shell.Run Quote(python) & " " & Quote(script), 1, False

Function Quote(value)
    Quote = Chr(34) & value & Chr(34)
End Function
