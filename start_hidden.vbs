Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
base = fso.GetParentFolderName(WScript.ScriptFullName)
shell.CurrentDirectory = base
' ASCII-only script; ChrW preserves the Chinese batch filename.
batch = base & "\" & ChrW(&H542F) & ChrW(&H52A8) & ".bat"
shell.Run Chr(34) & batch & Chr(34), 0, False
