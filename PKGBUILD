pkgname=vr-manager-gtk
pkgver=0.1.0
pkgrel=1
pkgdesc="GTK4/libadwaita manager for OpenXR runtimes (Monado/WiVRn) and Proton containers"
arch=('any')
url="https://github.com/leleya-X/vr-manager"
license=('MIT')
depends=(
  'python'
  'python-gobject'
  'gtk4'
  'libadwaita'
)
optdepends=(
  'protontricks: 容器深度测试（wine reg query）'
  'monado: Monado OpenXR runtime'
  'wivrn: WiVRn 无线串流 runtime'
  'nvidia-prime: 独显启动（prime-run）'
)
install=vr-manager-gtk.install
source=(
  'vr_manager.py'
  'vr-manager-gtk.desktop'
  'vr-manager-gtk.svg'
  'vr-manager-gtk.install'
  'LICENSE'
  'README.md'
)
sha256sums=('SKIP' 'SKIP' 'SKIP' 'SKIP' 'SKIP' 'SKIP')

package() {
  install -Dm755 "$srcdir/vr_manager.py" "$pkgdir/usr/bin/vr-manager-gtk"
  install -Dm644 "$srcdir/vr-manager-gtk.desktop" \
    "$pkgdir/usr/share/applications/vr-manager-gtk.desktop"
  install -Dm644 "$srcdir/vr-manager-gtk.svg" \
    "$pkgdir/usr/share/icons/hicolor/scalable/apps/vr-manager-gtk.svg"
  install -Dm644 "$srcdir/LICENSE" \
    "$pkgdir/usr/share/licenses/$pkgname/LICENSE"
  install -Dm644 "$srcdir/README.md" \
    "$pkgdir/usr/share/doc/$pkgname/README.md"
}
