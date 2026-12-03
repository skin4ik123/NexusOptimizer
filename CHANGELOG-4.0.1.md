# Nexus Optimizer 4.0.1

## Updating keeps your settings

- Installing a new version over an old one no longer resets the settings, the language and the history. Windows Installer removed the previous version together with its data folder; the setup program now copies the folder aside and puts back whatever went missing. This also protects the update from 4.0.0 and older versions.

## Keyboard shortcuts

- **F2** on the Scanner page scans with the current settings (other pages ignore it). It never stops a scan that is running (Esc does).
- **Ctrl+Delete** clears the list of the current page; scanned pages go to the recovery list, as with the button. In a text field it deletes the next word, as usual.
- The Scan button shows "F2", the clear buttons show the shortcut in their tooltip, and Settings has a "Keyboard shortcuts" card with all of them (Ctrl+O, Ctrl+Enter, Delete, Ctrl+Delete, Ctrl+A, Esc, F2).

## Verification

- Windows CI installs the published 4.0.0, writes settings and history into the real profile, upgrades with the new setup program and checks they survived; it also shows the plain MSI upgrade that used to remove them.
