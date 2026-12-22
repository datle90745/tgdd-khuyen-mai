Option Explicit

Dim files, shell, folder, nodePath, launcher, command, exitCode
Set files = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

If WScript.Arguments.Count <> 1 Then WScript.Quit 2
nodePath = WScript.Arguments(0)
If Not files.FileExists(nodePath) Then WScript.Quit 2

folder = files.GetParentFolderName(WScript.ScriptFullName)
launcher = files.BuildPath(folder, "fpt_background.mjs")
If Not files.FileExists(launcher) Then WScript.Quit 2

shell.CurrentDirectory = files.GetParentFolderName(folder)
command = Chr(34) & nodePath & Chr(34) & " " & Chr(34) & launcher & Chr(34)
exitCode = shell.Run(command, 0, True)
WScript.Quit exitCode
