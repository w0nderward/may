/* Bottom sheets for the phone tab bar. Adapted from OdoDash (MIT, copyright
   moshiur-hridoy), itself a fork of May. */
(function () {
        var lastTrigger = null;
        function open(sheet, trigger) {
            lastTrigger = trigger;
            // A sheet hidden some other way (back/forward cache) may still
            // carry drag state; clear it so the opening animation plays.
            var panel = sheet.querySelector('.sheet__panel');
            if (panel) { panel.classList.remove('is-dragging', 'is-settling'); panel.style.transform = ''; }
            sheet.classList.remove('is-swiped');
            sheet.hidden = false;
            document.documentElement.style.overflow = 'hidden';
            var first = sheet.querySelector('.sheet__grid a, .sheet__grid button');
            if (first) first.focus({ preventScroll: true });
        }
        function close(sheet) {
            if (sheet.hidden || sheet.classList.contains('is-closing')) return;
            sheet.classList.add('is-closing');
            setTimeout(function () {
                sheet.classList.remove('is-closing', 'is-swiped');
                var panel = sheet.querySelector('.sheet__panel');
                if (panel) { panel.classList.remove('is-settling'); panel.style.transform = ''; }
                sheet.hidden = true;
                document.documentElement.style.overflow = '';
                if (lastTrigger) lastTrigger.focus({ preventScroll: true });
            }, 190);
        }
        // The handle promises a drag, so a sheet follows a finger pulling it
        // down and closes past a quarter of its height (or on a quick flick).
        // It only starts when the panel is scrolled to its top, so scrolling
        // a long sheet back up does not close it. Desktop shows a dialog.
        function enableSwipe(sheet) {
            var panel = sheet.querySelector('.sheet__panel');
            if (!panel) return;
            var startY = null, dy = 0, startTime = 0;
            panel.addEventListener('touchstart', function (e) {
                if (window.matchMedia('(min-width: 640px)').matches || panel.scrollTop > 0) { startY = null; return; }
                startY = e.touches[0].clientY; dy = 0; startTime = Date.now();
            }, { passive: true });
            panel.addEventListener('touchmove', function (e) {
                if (startY === null) return;
                dy = Math.max(0, e.touches[0].clientY - startY);
                if (dy > 4) {
                    panel.classList.add('is-dragging');
                    panel.style.transform = 'translateY(' + dy + 'px)';
                }
            }, { passive: true });
            panel.addEventListener('touchend', function () {
                if (startY === null) return;
                startY = null;
                if (!panel.classList.contains('is-dragging')) return;
                panel.classList.remove('is-dragging');
                panel.classList.add('is-settling');
                var flick = dy > 40 && Date.now() - startTime < 250;
                if (dy > panel.offsetHeight / 4 || flick) {
                    panel.style.transform = 'translateY(100%)';
                    sheet.classList.add('is-swiped');
                    close(sheet);
                } else {
                    panel.style.transform = '';
                }
            });
        }
        document.querySelectorAll('[data-sheet-open]').forEach(function (btn) {
            btn.addEventListener('click', function () {
                open(document.getElementById(btn.dataset.sheetOpen), btn);
            });
        });
        document.querySelectorAll('.sheet').forEach(function (sheet) {
            sheet.querySelectorAll('[data-sheet-close]').forEach(function (el) {
                el.addEventListener('click', function () { close(sheet); });
            });
            enableSwipe(sheet);
        });
        document.addEventListener('keydown', function (e) {
            if (e.key !== 'Escape') return;
            document.querySelectorAll('.sheet:not([hidden])').forEach(close);
        });
})();
