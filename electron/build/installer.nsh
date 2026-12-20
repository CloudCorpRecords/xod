; Xod installer additions (issue #97).
;
; The one-click installer's long quiet stretch is the bundled Python
; runtime being unpacked (about 780 MB installed). On an older machine
; that takes 10 minutes or more with the progress bar barely moving, and
; users kill the installer thinking it froze — which leaves a half-written
; install behind (the app then cannot start its backend; the bootstrap's
; resources check catches that shape and offers a repair reinstall).
; Keep one plain line on the installer window for the whole run saying so.
!macro customHeader
  BrandingText "Xod Setup - unpacking can take 10 minutes or more on older PCs. It is not frozen: please leave this window open until Xod starts."
!macroend
