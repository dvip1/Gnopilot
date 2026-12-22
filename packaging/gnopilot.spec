# Built by "make rpm" from the working tree. One noarch package for Fedora and openSUSE, so
# requirements that are named differently there are written as alternatives.
Name:           gnopilot
Version:        1
# make rpm RPM_RELEASE=3 makes a rebuild that upgrades an installed package.
Release:        %{?gnopilot_release}%{!?gnopilot_release:2}
Summary:        Chat with AI agents from any app
License:        GPL-3.0-or-later AND MIT
Source0:        %{name}-%{version}.tar.gz
BuildArch:      noarch

BuildRequires:  make
BuildRequires:  python3
BuildRequires:  desktop-file-utils
BuildRequires:  (appstream or AppStream)

# openSUSE's python3-base has no sqlite3.
Requires:       python3 >= 3.12
Requires:       python3-gobject
Requires:       python3-pydantic >= 2
Requires:       gtk4 >= 4.16
Requires:       libadwaita >= 1.8
Requires:       gtksourceview5
Requires:       libsecret
Requires:       (webkitgtk6.0 or typelib-1_0-WebKit-6_0)
# openSUSE's libraries satisfy the names above without the introspection data Python needs.
Requires:       (python3-gobject-Gdk if libgtk-4-1)
Requires:       (typelib-1_0-Gtk-4_0 if libgtk-4-1)
Requires:       (typelib-1_0-Adw-1 if libadwaita-1-0)
Requires:       (typelib-1_0-GtkSource-5 if libgtksourceview-5-0)
Requires:       (typelib-1_0-Secret-1 if libsecret-1-0)
# GTK's introspection data needs cairo's, which Fedora's GTK packages don't pull in.
Requires:       (gobject-introspection or girepository-1_0)
Requires:       hicolor-icon-theme
# Screenshots and the file chooser, dictation, and the Changes tab.
Recommends:     xdg-desktop-portal
Recommends:     (pipewire-utils or pipewire-tools)
Recommends:     (git-core or git)
Provides:       bundled(js-temml) = 0.14.1

%description
Gnopilot brings the AI agents installed on your computer to your desktop. Ask
from a small launcher that a keyboard shortcut opens over any app, or work in a
full window with tabs, files and changes.

It runs on any desktop. The launcher is optional, and its shortcut can be set
from the app on GNOME, KDE Plasma, Cinnamon, COSMIC, Xfce and MATE. A GNOME
Shell extension is included and stays off until you turn it on in the app.

%prep
%autosetup

%build

%install
make install-system DESTDIR=%{buildroot} PREFIX=%{_prefix} PYTHON=%{__python3}
# The app's folder is read-only for users, so Python can't cache these itself. They are not
# checked against the sources, because packaging tools change the files' times afterwards.
%{__python3} -m compileall -q -f --invalidation-mode unchecked-hash -s %{buildroot} -p / \
    %{buildroot}%{_datadir}/gnopilot/gnopilot

%check
desktop-file-validate %{buildroot}%{_datadir}/applications/io.github.Gnopilot.desktop
appstreamcli validate --no-net %{buildroot}%{_datadir}/metainfo/io.github.Gnopilot.metainfo.xml || :

%files
%license LICENSE gnopilot/assets/temml-LICENSE.txt
%doc README.md
%{_bindir}/gnopilot
%{_datadir}/gnopilot/
%{_datadir}/applications/io.github.Gnopilot.desktop
%{_datadir}/metainfo/io.github.Gnopilot.metainfo.xml
%{_datadir}/icons/hicolor/scalable/apps/io.github.Gnopilot.svg
# Shared with gnome-shell, which this package doesn't need.
%dir %{_datadir}/gnome-shell
%dir %{_datadir}/gnome-shell/extensions
%{_datadir}/gnome-shell/extensions/gnopilot@local/
