# HD-хаптика DualSense по Bluetooth

Статус: **этап 1 готов и встроен в приложение (0.3.0-beta)**: отправка PCM в контроллер подтверждена на железе (репорт 0x32,
раскладка `dongle`, s8, 3 кГц стерео, 32 кадра каждые 10,667 мс; все 8 вариантов матрицы ощущались одинаково). Этап 2 (хаптика из игр) — **реализован в 0.4.0-beta** (по умолчанию выключен), статус — раздел «Этап 2: статус» в конце; разделы 6.x ниже — исходный план.
Код: `ps5joystick/core/haptics_bt.py` (формат), `core/haptics_engine.py` (поток + микшер), `core/haptic_clips.py` (клипы),
тест-утилита `tools/haptics_bt_test.py`, тесты `tests/test_haptics_bt.py`, `tests/test_haptics_engine.py`.

### Этап 1 в приложении (0.3.0)
- `HapticsEngine` принадлежит `Bridge`. Поток 0x32 создаётся при первом `play()` и завершается, когда голосов не осталось
  (перед этим 4 тихих кадра): простой = ноль трафика 0x32. Пейсинг: waitable timer высокого разрешения + короткий spin, абсолютное
  расписание (дрейфа нет; при отставании >4 периодов пересинхронизация без «очереди»).
- Микшер: голос = клип (3 кГц стерео, float ±1) + gain + pan (−1 левая рука … +1 правая) + цикл; сумма × общая интенсивность
  (0–150 %), жёсткое ограничение ±1, перевод в s8. Смена gain сглаживается внутри кадра (без «ступенек»), остановка голоса — затухание за кадр.
- Один замок записи и один 4-бит seq на 0x31 и 0x32 — в `BTController` (`send_output`, `write_haptic_frame`, `write_haptic_setup`).
- Setup (0x32 control + 0x31 с flag0 = 0, flag1 = 0x62, power reduction 0, low-pass) шлётся при старте потока, если связь новая
  или прошло >10 с; он запоминается контроллером.
- Правило AnyPS5 (биты rumble в flag0 0x31 выводят актуаторы из аудио-режима): пока поток жив, `Bridge` вырезает rumble из
  вывода тестов; вывод игр пока не меняется (в этапе 2 придётся решить).
- Остановка: `stop_tests` / «Стоп всё», пауза и выход (`Bridge.stop`), потеря BT, отключение виртуального геймпада, смена теста.
- Нагрузка (замер без устройства, 3–4 голоса, фиктивный writer): ~6 % одного ядра, джиттер интервала 10,62–10,71 мс.
- Риск: 0x32 (94/с) + 0x31 (до 100/с у тестов отдачи) + входные репорты делят BT-канал; DS5BtHaptics режет повторные 0x31
  до раза в 500 мс. Если при стрельбе с хаптикой появятся рывки — снижать частоту 0x31 в отдаче.


## 1. Как это работает

По USB игры шлют хаптику как аудио-каналы 3–4 (4 канала, 48 кГц, 16 бит) UAC-интерфейса DualSense.
По Bluetooth аудио-интерфейса нет: контроллер принимает хаптику внутри HID output-репорта **0x32**
как **8-бит signed стерео PCM, 3 кГц** (родной формат PS Remote Play), кадрами по 32 сэмпла.
Контроллер сам играет их на двух voice-coil актуаторах (L/R).

## 2. Формат пакета (репорт 0x32, 142 байта)

Вариант `dongle` (по умолчанию; DS5Dongle / ds5-bt-haptics):

| Смещение | Значение | Что это |
|---|---|---|
| 0 | `0x32` | report id |
| 1 | `seq<<4` | 4-бит счётчик в старшем ниббле (общий с репортами 0x31 у DS5Dongle) |
| 2 | `0x91` | пакет 0x11 (управляющий) + флаг sized |
| 3 | `0x04` | длина: байт-маска + 3 байта |
| 4 | `0x66` (`0x67` с микрофоном) | маска; бит 6 байт не занимает |
| 5–6 | `48` | AudioBufferLength (16..127, по умолчанию 48) |
| 7 | counter | счётчик пакетов, +1 на каждый 64-байтный кадр |
| 8 | `0x92` | пакет 0x12 (хаптика) + sized; `0xD2` = два кадра |
| 9 | `0x40` | длина 64 (и для двойного кадра тоже 64) |
| 10–73 | L0 R0 L1 R1 ... | 32 стерео-сэмпла s8 (двойной кадр: 128 байт до 137) |
| 74–137 | 0 | заполнение |
| 138–141 | CRC32 LE | CRC32 от `0xA2` + байты 0..137 (seed `0xA2` как у 0x31) |

Вариант `sax` (SAxense.c): байты 2–12 = `91 07 FE 00 00 00 00 FF <counter> 92 40`, сэмплы с 13 по 76, остальное нули, CRC тот же.
Оба варианта описаны как рабочие разными авторами; в утилите переключается `--variant`.

Каденс: один кадр (32 сэмпла) каждые **10.667 мс** (93.75 репорта/с); с `--double` два кадра раз в 21.33 мс.
Тишину можно не слать (ds5-bt-haptics пропускает репорты после ~0.5 с тишины); при остановке — 4–6 нулевых кадров.

Windows: наибольший output-репорт BT DualSense — 0x39 (547 байт), `WriteFile` требует буфер `OutputReportByteLength`;
репорт добивается нулями (hidapi делает то же самое, контроллер играет нормально).
Писать нужно из одного потока с таймером высокого разрешения (waitable timer `HIGH_RESOLUTION` + spin); Windows 11 для окна-less
процессов округляет сон до 15.6 мс.

## 3. Уверенность по полям

| Поле | Уверенность | Почему |
|---|---|---|
| id 0x32, длина 142, CRC seed 0xA2 по 0..137, LE в конце | высокая | SAxense.c (код), DS5Dongle, AnyPS5, ds5-bt-haptics совпадают |
| 3 кГц, s8 signed, 32 сэмпла стерео/кадр, 10.667 мс | высокая | SAxense (3000 Гц, 64 байта), chiaki-ng (3 кГц) |
| тег 0x12/0x92, длина 0x40 | высокая | все источники |
| управляющий пакет `91 04 66 ..` (dongle) | средняя | код DS5Dongle/ds5-bt-haptics, у меня не проверено на железе |
| управляющий пакет `91 07 FE ..` (sax) | средняя–высокая | код SAxense, проверено автором на железе |
| счётчик в байте 7 (dongle) / 10 (sax) | средняя | реальное влияние не исследовано; шлём инкремент |
| seq в старшем ниббле байта 1 | средняя | SAxense держит 0 всегда; DS5Dongle шлёт общий счётчик с 0x31. Наше приложение шлёт 0x31 со своим seq — возможны пересечения (контроллер вроде не отбрасывает) |
| порядок каналов L,R | средняя | ffmpeg `s8` стерео в SAxense = L,R; проверить `left`/`right` |
| знак сэмплов | средняя | SAxense README противоречит сам себе (pipewire `u8`, ffmpeg `s8`); нулевой буфер = тишина => signed; DS5Dongle/ds5-bt-haptics используют int8 |
| «setup-репорт 0x31» (power reduction=0, low-pass) | средняя | см. раздел 3a; в утилите включён по умолчанию (`--no-setup` выключает) |
| 0x34/0x35/0x36/0x39 | — | 0x36/0x39 = хаптика + Opus-динамик (DS5Dongle); нам не нужны |

## 3a. Setup-репорт 0x31 перед стримом (исследование исходников)

Что шлёт каждый источник ДО/РЯДОМ с 0x32:

| Источник | Что шлёт |
|---|---|
| SAxense (`SAxense.c`) | **Ничего**: только 0x32 (`91 07 FE 00 00 00 00 FF cnt 92 40`), seq всегда 0. Работает на контроллере в состоянии по умолчанию (запущен под Linux, hid-playstation сам шлёт 0x31 при подключении) |
| DS5Dongle (`audio.cpp` `update_mic_status`, `main.cpp` `forward_output_report`) | При подключении 0x32 только с управляющим пакетом: `32 <seq<<4> 91 01 02 00..` (+CRC; бит0 маски = микрофон). Всё состояние (моторы/громкость/триггеры) идёт **не от донгла, а от хоста**: USB output 0x02 (47 байт `SetStateData`) пересылается как BT 0x31 (`31 <seq<<4> 10 <47 байт> ...`). Своё добавляет только из конфига (`trigger_reduce` → `AllowMotorPowerLevel` + `TriggerMotorPowerReduction`; при `AllowAudioControl` принудительно `NoiseCancelEnable=1`, иначе динамик приглушён). `0x32` haptics-only: `91 04 66 buf buf cnt 92 40 ...` |
| ds5-bt-haptics (`Protocol.cs`) | То же, что DS5Dongle, плюс отдельные 0x31: `BuildSpeakerInit` (flag0 `0x80`, `common[7]=0x08` NoiseCancel), `BuildVolume` (flag0 `0x30`, flag1 `0x02`, `common[4]=[5]=vol`, `common[9]` mute), `BuildLightbar`. **Мощность/low-pass не трогает** |
| **AnyPS5 #2056** | Единственный, кто явно: «перед стримом один 0x31: motor power reduction 0 и haptic low-pass on (`valid_flag1` биты `0x02\|0x20\|0x40`, `valid_flag0` = 0, т. к. его rumble-биты выводят актуаторы из аудио-режима). Иначе контроллер держит то, что выставил последний хост; видели 12.5 % от посланного уровня». Заголовок 0x32: `91 07 FE` + 5 байт глубины очереди (16) + counter + `92 40` |
| chiaki-ng | Мотор/хаптика по Remote Play-протоколу, аудио идёт по другому каналу; прямого эквивалента нет |

Раскладка 47-байт `SetStateData` (DS5Dongle `src/utils.h`; смещение в 0x31 = индекс + 3, CRC seed 0xA2 в байтах 74..77):

| common[] | Поле |
|---|---|
| 0 (flag0) | bit0 `EnableRumbleEmulation`, bit1 `UseRumbleNotHaptics` (**выставленный бит = rumble, а не хаптика**; в Linux это `COMPATIBLE_VIBRATION`/`HAPTICS_SELECT`), bit2/3 trigger FFB, bit4/5/6 громкость наушников/динамика/микрофона, bit7 `AllowAudioControl` |
| 1 (flag1) | bit0 mute-LED, **bit1 `AllowAudioMute`** (применяет common[9]), bit2 lightbar, bit3 reset lights, bit4 player LEDs, **bit5 `AllowHapticLowPassFilter`**, **bit6 `AllowMotorPowerLevel`**, bit7 `AllowAudioControl2` |
| 2,3 | rumble-эмуляция R/L (не нужны) |
| 4,5,6 | громкость наушников/динамика/микрофона |
| 7 | AudioControl: mic select, echo/noise cancel (bit3), **OutputPathSelect bit4-5**, input path |
| 9 | mute/power save: bit2 `HapticPowerSave`, bit7 `HapticMute` (+ mic/speaker/headphone mute) |
| 36 | **MotorPowerLevel**: младший ниббл `RumbleMotorPowerReduction` (0..7, шаг 12.5 %, это и есть хаптика-актуаторы), старший `TriggerMotorPowerReduction` |
| 39 | bit0 `HapticLowPassFilter` |

Вывод: гипотеза (a) подтверждается только AnyPS5 (reduction может остаться ненулевым, если последний хост его выставил); (e) уточнено — бит `0x02` в flag0 **не нужен**, наоборот, rumble-биты отключают аудио-путь; OutputPath (common[7] bit4-5) относится к аудиовыходу (динамик/наушники), хаптику не маршрутизирует.
Реализация (`haptics_bt.build_setup_report`): `31 <seq<<4> 10 | flag0=00 flag1=62 | ... common[9]=00 ... common[36]=00 ... common[39]=01 | CRC`; перед ним `build_audio_control_report` (0x32 `91 01 02`, как DS5Dongle при подключении). После теста шлётся нейтральный 0x31 (все valid-флаги 0 — ничего не перезаписывает; приложение/мост шлют своё состояние сами).
Важно: **запущенное приложение, пересылающее 0x31 от игры/тестов, может поставить rumble-флаги или power reduction и заглушить хаптику** — проверять на выключенных тестовых программах.

## 4. Источники

- SAxense (egormanga) — `SAxense.c`, README: https://github.com/egormanga/SAxense (MPL-2.0; автор просит указывать ссылку https://apps.sdore.me/SAxense)
- DS5Dongle (awalol), `src/audio.cpp`, `src/main.cpp`, `src/usb_descriptors.cpp`: https://github.com/awalol/DS5Dongle
- ds5-bt-haptics (yyusvf) — `Protocol.cs`, `Streaming.cs`, `Timing.cs`, `Descriptors.cs`, `UsbIp.cs`, `VirtualDualSense.cs`: https://github.com/yyusvf/ds5-bt-haptics (то же, что этап 2, на usbip-win2)
- AnyPS5 issue #2056 (описание формата 0x32): https://github.com/boykopovar/AnyPS5/issues/2056
- chiaki-ng `gui/src/streamsession.cpp` (3 кГц s16 хаптика): https://github.com/streetpea/chiaki-ng
- usbip-win2: https://github.com/vadimgrn/usbip-win2

## 5. Проверка на железе (для пользователя)

```
python tools/haptics_bt_test.py pulse --dry-run          # без устройства
python tools/haptics_bt_test.py left                     # реально
python tools/haptics_bt_test.py all --gain 1.5
python tools/haptics_bt_test.py pulse --variant sax      # если dongle молчит
```
Утилита открывает BT-пад write-only с share read+write. Если приложение держит пад «эксклюзивно»
(`BTController`: `GENERIC_WRITE` + `FILE_SHARE_READ`), Windows откажет в открытии — утилита сообщит об этом.
Если тишина: 1) `--variant sax`; 2) `--gain 3`; 3) `--double`; 4) setup 0x31 включён по умолчанию (`--no-setup` — выключить).

Слабо чувствуется? Прогон матрицы (8 вариантов по 2 с, номер печатается перед каждым):
```
python tools/haptics_bt_test.py matrix            # --freq 150 --shape square по умолчанию квадрат
```
Нумерация (setup off идёт первым, т. к. setup запоминается контроллером): 1 dongle s8 off, 2 dongle u8 off, 3 sax s8 off, 4 sax u8 off,
5 dongle s8 on, 6 dongle u8 on, 7 sax s8 on, 8 sax u8 on. Отдельно: `tone --freq 80..300 --shape square`, `kick`, `--sign u8`, `--variant anyps5`.
`u8`: байт = s8 + 128 (тишина = 128, не 0).

## 6. Этап 2: хаптика из игр (эмуляция UAC-интерфейса в виртуальном USB DualSense)

### 6.1 Дескрипторы настоящего DualSense
Полная конфигурация (227 байт = `0xE3`, 4 интерфейса, full-speed) есть в
`ds5-bt-haptics/DS5BtHaptics/Descriptors.cs` (выгружена из DS5Dongle `usb_descriptors.cpp`, MIT):

- IF0 — Audio Control (UAC1): input terminal USB-streaming (4 канала) → feature unit (mute/volume) → output terminal динамик; плюс путь микрофона.
- IF1 — Audio Streaming, динамик/хаптика: alt0 без полосы, alt1 = 4 канала, 16 бит, 48000 Гц, **ISO OUT EP 0x01**, `wMaxPacketSize=0x0188` (392 = 49 кадров×8 байт), `bmAttributes=0x09` (isochronous adaptive).
- IF2 — Audio Streaming, микрофон: alt1 = 2 канала, 16 бит, 48 кГц, **ISO IN EP 0x82**, 196 байт.
- IF3 — HID: interrupt IN **0x84** / OUT **0x03**, 64 байта, report descriptor 337 байт (0x151).

В нашем `usbip_server.py` сейчас только HID-интерфейс (iface 0, те же EP 4/3). Придётся: поставить HID на IF3 (EP те же — удачно), добавить IF0–IF2, поправить `wTotalLength`, `NumInterfaces` в `usb_device_struct`/devlist (interface class-тройки 01/01/00, 01/02/00, 01/02/00, 03/00/00).

### 6.2 Поддерживает ли usbip-win2 isochronous
Да, на практике: ds5-bt-haptics делает ровно это (usbip-win2 + виртуальный DualSense с ISO EP, Windows 11, игры 007 First Light и др.).
В драйвере usbip-win2 (UDE-клиент) есть обработка `_URB_ISOCH_TRANSFER` (`drivers/ude/urbtransfer.cpp`); явного описания в README нет — **уверенность высокая, но по косвенным данным** (проверить собственным тестом).
Ограничение: скорость устройства в devlist/import надо отдавать full-speed (2), как у нас; 1 ISO-пакет = 1 мс.

### 6.3 Как приходит ISO OUT в USB/IP
`USBIP_CMD_SUBMIT` (48-байт заголовок): `direction=0`, `ep=1`, `transfer_flags`, `transfer_buffer_length`, `start_frame`,
`number_of_packets = N` (>0, у Windows обычно 1–10+ пакетов по ~384–392 байта), `interval`. Далее идут:
сначала данные OUT (`transfer_buffer_length` байт — N склеенных ISO-пакетов), потом **N×16 байт** iso-дескрипторов
(`offset, length, actual_length, status`, big-endian). Ответ `RET_SUBMIT`: `number_of_packets=N`, `actual_length` (сумма), `error_count=0`,
без данных (для OUT) и **с N×16 байт дескрипторов** в конце (`actual_length` заполнен). Наш `ret_submit()` пока шлёт `number_of_packets=0` и не читает
дескрипторы корректно — нужна отдельная ветка.
**Критично:** ответы надо отдавать «в реальном времени» (1 пакет = 1 мс). Если отвечать мгновенно или пачками, Windows сбрасывает аудио-эндпоинт
(опыт ds5-bt-haptics). Нужен планировщик завершения URB (поток + high-resolution timer). Также `CMD_UNLINK` для ISO URB и `SET_INTERFACE`/`GET_INTERFACE` (alt 0/1).

### 6.4 Что ещё нужно в control-канале
UAC1 class requests на feature unit (mute/volume: SET_CUR, GET_CUR, GET_MIN/MAX/RES) и sampling frequency на EP (SET_CUR 48000) — иначе Windows считает устройство сломанным (в ds5-bt-haptics ~100 строк). Строки/serial, `bcdDevice`, MAC в feature 0x09 — уже есть в мосте.

### 6.5 Конвейер
ISO OUT пакет (4ch int16 LE @48 кГц, 48 кадров/мс) → `extract_channels(..., (2,3))` (каналы 3–4) → `Resampler48kTo3k` (÷16, антиалиасинг) → float → s8 (×gain) →
очередь 32-сэмпловых кадров → отдельный поток `HapticStream` + точный пейсер 10.667 мс → `WriteFile` в BT-пад. Каналы 1–2 (динамик) — игнорировать (или потом Opus, как DS5Dongle).
Нужен jitter-буфер ~30–60 мс; при тишине >0.5 с — перестать слать. Python: 288 тыс. MAC/с на FIR — терпимо; при нагрузке заменить на 16-кратное усреднение или numpy (опционально).

### 6.6 Риски и оценка
| Риск | Оценка |
|---|---|
| Реализация ISO в `usbip_server.py` (парсинг, тайминг 1 мс, unlink) | средний; reference-код на C# есть; Python-таймеры на Windows (нужен waitable timer, GIL-джиттер) |
| Windows сбрасывает аудио-эндпоинт при рваных ответах | средний |
| Один BT-канал: 0x32 (94/с) + 0x31 (до 100/с) + input 0x31 (~250/с) делят полосу; DS5BtHaptics режет повторные 0x31 до 1 раза в 500 мс | средний; нужен фильтр в мосте |
| seq-счётчик общий с 0x31 | низкий–средний |
| Игры, не отдающие хаптику (только libScePad/нативные — работают; XInput/SDL-игры хаптику не шлют) | продуктовый, не технический |
| Нативные BT-хаптика у некоторых игр (Cyberpunk) конфликтует с мостом | низкий |
| Python/GIL-задержки WriteFile → пропадания | средний; отдельный поток, `ThreadPriority`, при необходимости ctypes-код в потоке без Python-объектов |
| Лицензии: MPL-2.0 у SAxense/DS5Dongle/ds5-bt-haptics — при портировании сохранить заголовки/ссылки | низкий |

**Вердикт: реализуемо** (подтверждено готовым проектом ds5-bt-haptics на тех же компонентах). Оценка: 2–4 дня работы
(дескрипторы + UAC control — 0.5–1 день, ISO-сервер с таймингом — 1–2 дня, ресемплинг/пейсинг/интеграция в мост — 1 день, отладка с реальной игрой — +1 день).
Главный риск — тайминг Python; запасной вариант — вынести ISO-планировщик и пейсер BT в маленький ctypes/C-хелпер. Сначала подтвердить этап 1 на железе.


## 7. Этап 2: статус (0.4.0-beta)

Код: `core/usb_audio.py` (дескрипторы, UAC1, ISO-формат, `IsoScheduler`), `core/game_haptics.py` (каналы 3–4 → 3 кГц → jitter-буфер),
`core/usbip_server.py` (режим `game_haptics`), `core/haptics_engine.py` (голос «игра» в микшере), `core/audio_test.py` (тестовый звук),
`tools/game_haptics_testserver.py`, тесты `tests/test_game_haptics.py`. Источники дескрипторов и обработки ISO: ds5-bt-haptics
(yyusvf, MIT, https://github.com/yyusvf/ds5-bt-haptics: `Descriptors.cs`, `UsbIp.cs`, `VirtualDualSense.cs`, `Timing.cs`) и DS5Dongle (awalol, MIT; `src/audio.cpp` - MPL-2.0).

### Как включить
Настройки → «Хаптика из игр (виртуальная звуковая карта геймпада)» (по умолчанию выкл; `game_haptics` в `%APPDATA%\DS5Bridge\settings.json`).
Приложение переподключает только свой порт usbip (`usbip port` → порт с `127.0.0.1:3240` → `usbip detach -p N`, потом attach).
Windows добавит аудиоустройство «DualSense Wireless Controller» (динамики 4 кан. + микрофон). Проверка без игры: «Тест: звук в хаптику».
Игра должна выводить звук (хаптику) на это устройство; Sony-игры/libScePad находят его сами, у остальных выбрать устройство вручную.

### Что делает
- Выкл = прежнее HID-only устройство (проверено тестом побайтно). Вкл = полный DualSense 227 байт (4 интерфейса), строки те же.
- ISO OUT: Windows шлёт URB по 10 пакетов × 384 байта (4 кан. × int16 × 48 кадров). Завершаются в реальном времени: N пакетов = N мс
  после предыдущего URB (поток с high-resolution waitable timer), звук передаётся дальше в момент начала его воспроизведения.
  ISO IN (микрофон): тишина, 192 байта на пакет, тоже по таймеру.
- Каналы 3–4 → `Resampler48kTo3k` → буфер (prefill 32 мс, цель 40 мс, при >60 мс отбрасывается самое старое) → `HapticsEngine` (общие gain 0–150 % и
  выключатель «Хаптика» действуют и на игры; микс с клипами тестов) → 0x32. После ~300 мс тишины поток 0x32 завершается (4 тихих кадра).
- Каналы 1–2 (динамик), громкость/mute Windows (UAC feature unit) и микрофон на хаптику не влияют; громкость/mute только запоминаются.
- Вывод игры (USB 0x02 → BT 0x31) не меняется. Если игра ставит `UseRumbleNotHaptics` / rumble-биты, актуаторы могут перейти в режим rumble
  и заглушить аудио-хаптику (правило AnyPS5): это поведение игры, мост не вмешивается. Если так — выключить в игре вибрацию или хаптику.

### Измерено на железе (тестовый порт 3241, заглушка вместо BT; Windows 11, usbip-win2 0.9.8.1)
- Подключение: Windows перебирает UAC-запросы (GET_CUR/MIN/MAX/RES обоих feature unit), SET_INTERFACE alt 0, потом alt 1 при воспроизведении.
- ISO OUT: 100 URB/с по 10 пакетов, ровно 1000 пакетов/с, 384 000 байт/с, start_frame = 0 (ASAP; эхо в ответе).
- Опоздание завершений: среднее 0,1–0,25 мс, максимум 0,9 мс, ни одного >2 мс (4877 URB за ~49 с, 0 unlink, 0 отбрасываний, 1 недобор в конце).
- Содержимое: левая/правая/обе руки (L, R, B по 450 мс с паузами 150 мс) приходят в каналы 3 и 4 и выходят в 0x32 с теми же сегментами; пик 26214 → s8 102.
- Задержка от доставки аудио до первого кадра 0x32 ≈ 43 мс (prefill + 1 период). 94 кадра 0x32/с при потоке, 0 при простое.
- CPU тестового процесса: ≈ 9–14 % одного ядра во время потока (включая spin пейсеров и диагностику), 0 % в простое.

### Не проверено / известные ограничения
- Реальная игра и реальная доставка по BT на этом пути (на тесте — заглушка; BT-часть 0x32 проверена на железе в этапе 1).
- ISO IN микрофона на железе: Windows запись не открывал (формат проверен юнит-тестами).
- Задержка ≈ 45–50 мс + BT; риск «рывков» из-за общего BT-канала (0x32 94/с + 0x31 игры) остаётся (см. этап 1).
- Python/GIL: нагрузка на тот же процесс (UI) может дать единичные опоздания; сейчас запас большой (макс 0,9 мс).
- Игры, что шлют хаптику не звуком (XInput/SDL, нативная BT-хаптика), этим путём не затрагиваются.
- При включённом режиме у Windows два дополнительных аудиоустройства (динамики/микрофон «DualSense»); не выбирать их как вывод по умолчанию.
- usbip-win2 ведёт «автоподключение»: `detach --all`/потеря BT в приложении отключает и этот порт; `detach -p N` отменяет автоподключение для порта.
