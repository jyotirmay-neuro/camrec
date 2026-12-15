; In-lab camrec installer. Build only from the checked portable bundle.
#ifndef BundleDir
  #define BundleDir AddBackslash(SourcePath) + "..\\..\\dist\\camrec"
#endif

[Setup]
AppId=camrec
AppName=camrec
AppVersion=0.1
AppPublisher=camrec contributors
DefaultDirName={localappdata}\Programs\camrec
DefaultGroupName=camrec
PrivilegesRequired=lowest
WizardStyle=modern
OutputDir=..\..\dist\setup
OutputBaseFilename=camrec-0.1-setup
Compression=lzma2
SolidCompression=yes
LicenseFile=..\..\LICENSE
UninstallDisplayIcon={app}\runtime\Lib\site-packages\camrec\ui\assets\camrec.ico
SetupIconFile=..\..\src\camrec\ui\assets\camrec.ico

[Files]
Source: "{#AddBackslash(BundleDir)}*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{group}\camrec"; Filename: "{app}\START camrec.bat"; IconFilename: "{app}\runtime\Lib\site-packages\camrec\ui\assets\camrec.ico"
Name: "{group}\Check this PC"; Filename: "{app}\CHECK this PC.bat"
Name: "{group}\How to use camrec"; Filename: "{app}\HOW TO USE.txt"
