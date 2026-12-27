<p align="center"><img src="docs/img/icon.png" width="128" alt="hlrn_ps5_gamepad"></p>
<h1 align="center">hlrn_ps5_gamepad</h1>
<p align="center">Делает из геймпада PS5 (DualSense), подключённого по Bluetooth, проводной. Так игры на компьютере могут включить адаптивные курки без кабеля.</p>
<p align="center"><a href="https://github.com/hellrunner/hlrn_ps5_gamepad/releases"><b>Скачать</b></a> · один exe, Python не нужен · Windows 11, 64 бита · <b>бета</b></p>
<p align="center">
  <a href="https://github.com/hellrunner/hlrn_ps5_gamepad/actions/workflows/build.yml"><img src="https://github.com/hellrunner/hlrn_ps5_gamepad/actions/workflows/build.yml/badge.svg" alt="Сборка"></a>
</p>

![Главная](docs/img/home.png)

## Что умеет
- **Адаптивные курки по Bluetooth** - Windows видит проводной DualSense и передаёт геймпаду то, что шлёт игра.
- **Проверка курков без игры** - пистолет, автомат, лук, педаль газа, машина, тугой ход и щелчок.
- **Тонкая вибрация** - шаги, дождь, выстрелы, двигатель на вкладке "Тесты". Передача такой вибрации из игр - бета, по умолчанию выключена.
- **Подсветка** - свой цвет, цвет по заряду, индикаторы игрока.
- **Стики и кнопки** - проверка дрейфа и круга, калибровка. Полезно, если стики заменены на датчики Холла.
- **Профили** - своя подсветка и сила курков для каждой игры, включаются сами.
- **Трей** - заряд, предупреждение о разрядке, выключение геймпада.

<table>
  <tr>
    <td width="50%" align="center"><b>Курки</b><br><img src="docs/img/triggers.png" alt="Курки"></td>
    <td width="50%" align="center"><b>Тесты</b><br><img src="docs/img/tests.png" alt="Тесты"></td>
  </tr>
  <tr>
    <td width="50%" align="center"><b>Подсветка</b><br><img src="docs/img/lightbar.png" alt="Подсветка"></td>
    <td width="50%" align="center"><b>Стики и кнопки</b><br><img src="docs/img/sticks.png" alt="Стики и кнопки"></td>
  </tr>
  <tr>
    <td width="50%" align="center"><b>Профили</b><br><img src="docs/img/profiles.png" alt="Профили"></td>
    <td width="50%" align="center"><b>Настройки</b><br><img src="docs/img/settings.png" alt="Настройки"></td>
  </tr>
</table>

*Снимки сделаны в демо-режиме, данные на них придуманы.*

## Что проверено, а что нет
Это бета, поэтому честно:
- **Проверено** на одном компьютере с Windows 11 и одном DualSense: подключение, курки, вибрация, подсветка, стики и кнопки в самой программе.
- **Не проверено:** курки и тонкая вибрация в самих играх, профили с настоящей игрой, другие компьютеры, Windows 10, DualSense Edge.
- **Известно:** игра может увидеть сразу два геймпада, настоящий и виртуальный. Если нажатия двоятся или курки молчат, причина может быть в этом.

Попробовал в игре - [расскажи, что получилось](https://github.com/hellrunner/hlrn_ps5_gamepad/issues/new/choose), это сейчас самое полезное.

## Как запустить
1. **Поставь драйвер** [usbip-win2](https://github.com/vadimgrn/usbip-win2/releases/tag/v.0.9.8.1), файл `USBip-0.9.8.1-x64.exe`. Папку установки не меняй. Во время установки USB-устройства перезапустятся, мышь и клавиатура могут на секунду пропасть.
2. **Подключи геймпад по Bluetooth:** зажми PS и Create, пока он не замигает, затем добавь его в "Параметры" - "Bluetooth и устройства".
3. **Скачай и запусти** `hlrn_ps5_gamepad.exe` со страницы [Releases](https://github.com/hellrunner/hlrn_ps5_gamepad/releases). Windows может показать "Система Windows защитила ваш компьютер": файл не подписан. Нажми "Подробнее" - "Выполнить в любом случае".
4. На "Главной" в карточке "Для игр" должно быть "Проводной". Теперь запускай игру.

Закрытие окна прячет программу в трей, полный выход - в меню трея. Посмотреть программу без геймпада и драйвера можно с ключом `--demo`.

### Если не работает
- **"Нет драйвера"** - поставь usbip-win2 и перезапусти программу.
- **Курки не чувствуются в игре** - игра должна сама поддерживать адаптивные курки DualSense на ПК. Попробуй отключить для неё Steam Input.
- **Виртуальный геймпад завис** - закрой программу и выполни `& "C:\Program Files\USBip\usbip.exe" detach --all`. Команда отключит все устройства usbip.

## Как удалить
Выключи в настройках запуск вместе с Windows, выйди через трей и удали exe. Драйвер удаляется в "Установленные приложения" - "USBip", настройки лежат в `%APPDATA%\DS5Bridge`.

## Что дальше
- Спрятать настоящий геймпад от игр, чтобы они видели только виртуальный.
- Свои эффекты курков в профилях: например, "Пистолет" на R2 в игре, которая не знает про DualSense.
- Установка драйвера почти в один клик.

## Как это работает
Программа читает геймпад по Bluetooth и поднимает на самом компьютере (`127.0.0.1:3240`) сервер USB/IP. Драйвер usbip-win2 подключается к нему, и Windows видит обычный проводной DualSense. Команды игры для курков, вибрации и подсветки идут обратно в геймпад. По умолчанию программа ничего в них не меняет. В интернет она ничего не отправляет.

Подробно о тонкой вибрации по Bluetooth - в [docs/HAPTICS.md](docs/HAPTICS.md).

## Запуск из кода и сборка
Нужен Python 3.12.

```powershell
pip install -r requirements.txt
python run_app.pyw                          # программа
python run_app.pyw --demo                   # демо, без геймпада и драйвера
python -m unittest discover -s tests        # тесты
powershell -File packaging/build.ps1        # release\hlrn_ps5_gamepad.exe
```

## Участие и лицензия
Как помочь - в [CONTRIBUTING.md](CONTRIBUTING.md), история версий - в [CHANGELOG.md](CHANGELOG.md).

Лицензия [MIT](LICENSE), кроме `ps5joystick/core/haptics_bt.py`: он под [MPL-2.0](LICENSES/MPL-2.0.txt). Чужие проекты, без которых этого бы не было, перечислены в [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

Проект неофициальный и не связан с Sony. PlayStation, PS5 и DualSense - товарные знаки Sony Interactive Entertainment.
