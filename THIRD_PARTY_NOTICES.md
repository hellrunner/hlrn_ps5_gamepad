# Чужие проекты

## Использовано в коде
- **[SAxense](https://github.com/egormanga/SAxense)** (egormanga, MPL-2.0, https://apps.sdore.me/SAxense) и **[DS5Dongle](https://github.com/awalol/DS5Dongle)** (awalol, `src/audio.cpp`, MPL-2.0) - формат тонкой вибрации по Bluetooth. По ним сделан `ps5joystick/core/haptics_bt.py`, поэтому он распространяется под [MPL-2.0](LICENSES/MPL-2.0.txt).
- **[ds5-bt-haptics](https://github.com/yyusvf/ds5-bt-haptics)** (MIT) и **DS5Dongle** (MIT) - описание звуковой части USB-геймпада в `ps5joystick/core/usb_audio.py`. Текст лицензии ниже.

## Источники сведений о формате
- TriggerEffectGenerator (Nielk1) и [dualsensectl](https://github.com/nowrep/dualsensectl) - формат эффектов курков.
- [AnyPS5](https://github.com/boykopovar/AnyPS5/issues/2056), [chiaki-ng](https://github.com/streetpea/chiaki-ng), hid-playstation из ядра Linux.

## Внутри exe
- **[Qt 6 и PySide6](https://doc.qt.io/qtforpython-6/)** - [LGPL-3.0](LICENSES/LGPL-3.0.txt) (вместе с [GPL-3.0](LICENSES/GPL-3.0.txt)). Код Qt не менялся, исходники: https://download.qt.io/official_releases/. Со своей версией Qt программу можно собрать через `packaging/build.ps1`.
- **[Python](https://www.python.org/)** - [лицензия PSF](LICENSES/Python.txt).
- **[PyInstaller](https://pyinstaller.org/)** - загрузчик, GPL-2.0 с исключением для собранных программ.

## Ставится отдельно
- **[usbip-win2](https://github.com/vadimgrn/usbip-win2)** (vadimgrn, BSD-2-Clause) - драйвер. В эту программу не входит, она скачивает его с официальной страницы, когда ты согласишься.
- **[HidHide](https://github.com/nefarius/HidHide)** (Eric Korff de Gidts, Nefarius Software Solutions, MIT) - необязательный драйвер, прячет Bluetooth-геймпад от игр. В программу не входит, скачивается так же.

## MIT: ds5-bt-haptics

    MIT License

    Copyright (c) 2026 yyusvf

    Permission is hereby granted, free of charge, to any person obtaining a copy
    of this software and associated documentation files (the "Software"), to deal
    in the Software without restriction, including without limitation the rights
    to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
    copies of the Software, and to permit persons to whom the Software is
    furnished to do so, subject to the following conditions:

    The above copyright notice and this permission notice shall be included in all
    copies or substantial portions of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
    IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
    FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
    AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
    LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
    OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
    SOFTWARE.

## MIT: DS5Dongle

    MIT License

    Copyright (c) 2026 awalol

    Permission is hereby granted, free of charge, to any person obtaining a copy
    of this software and associated documentation files (the "Software"), to deal
    in the Software without restriction, including without limitation the rights
    to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
    copies of the Software, and to permit persons to whom the Software is
    furnished to do so, subject to the following conditions:

    The above copyright notice and this permission notice shall be included in all
    copies or substantial portions of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
    IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
    FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
    AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
    LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
    OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
    SOFTWARE.
