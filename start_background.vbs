Option Explicit
Dim shell, fileSystem, projectRoot, batchFile, command
Set shell = CreateObject("WScript.Shell")
Set fileSystem = CreateObject("Scripting.FileSystemObject")
projectRoot = fileSystem.GetParentFolderName(WScript.ScriptFullName)
batchFile = fileSystem.BuildPath(projectRoot, "run_app.bat")
shell.CurrentDirectory = projectRoot
command = Chr(34) & batchFile & Chr(34) & " --background"
shell.Run command, 0, False
