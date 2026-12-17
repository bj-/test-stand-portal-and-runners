# Android по требованию на Windows

Исполнитель pytest в Docker получает задания Portal. Эмулятор Android с WHPX и Appium работают на Windows, где доступно аппаратное ускорение. Диспетчер host.py запускает их при первом задании и оставляет готовыми на время idle_seconds (по умолчанию 3600 секунд). На одном устройстве выполняется один прогон. Для нескольких устройств нужны отдельные профили, порты, каталоги и возможности агентов.

## Настройка

Создайте в Android SDK отдельный AVD и проверьте emulator -accel-check. В каталоге диспетчера рядом с host.py хранится локальный profile.json. В примере пути условные.

```json
{
  "avd":"Portal_API34", "gpu":"auto", "cores":4, "memory":4096, "console":5574, "appium_port":14729,
  "system_port":8296, "lock_port":14730, "idle_seconds":3600,
  "env":{"ANDROID_HOME":"C:/Tools/sdk","ANDROID_AVD_HOME":"C:/Portal/avd",
         "APPIUM_HOME":"C:/Tools/appium-home","JAVA_HOME":"C:/Tools/jdk"},
  "paths":["C:/Tools/node","C:/Tools/sdk/platform-tools","C:/Tools/jdk/bin"],
  "node":"C:/Tools/node/node.exe","appium_js":"C:/Tools/appium/node_modules/appium/index.js",
  "apk":"C:/Builds/app.apk","sha256":"контрольная сумма APK в нижнем регистре",
  "package":"org.example.app","ipc":"C:/Portal/android/ipc"
}
```

Путь ipc - отдельная пустая папка. Запустите `python host.py` (Python 3.11+), для автозапуска подключите к штатному запуску служб установки. Сигнал shutdown рядом со скриптом завершает диспетчер и его устройство. При изменении профиля перезапустите диспетчер между прогонами. Порты занятого устройства не перехватываются. При аварийном завершении диспетчера проверьте оставшиеся процессы до перезапуска.

Соберите образ из каталога agent командой `docker build -f android/Dockerfile --build-arg BASE=<образ> -t android-worker .`. В рабочем базовом образе нужны Debian, Python с venv, Git и Allure 3. Подключите каталог ipc как /device, токен агента в /run/secrets/token только на чтение и рабочие копии как для локального pytest. Укажите ANDROID_PROJECT (код проекта), AGENT_CAPABILITIES (отдельная возможность Android), PORTAL_URL. Локальное окружение проекта задает DEVICE_UDID вида emulator-5574 и APPIUM_URL вида http://host.docker.internal:14729. При ANDROID_ADAPTER=1 модуль adapter в PYTHONPATH запускает локальные мосты проекта. Через loopback устройства доступны локальные ресурсы хоста, используйте выделенный исполнитель для доверенных тестов.

## Контроль

При первом запуске в журнале задания видны ожидание Android и запуск, при следующем - повторное использование. Запрос обновляется каждые 8 секунд, через 60 секунд без обновления он устаревает. Отсчет простоя идет после завершения работы исполнителя, включая сборку отчета. При потере связи применяется тот же интервал простоя. Открытая страница каталога его не продлевает. Состояния starting, ready, idle и off видны в ipc/response.json. Журналы host.log, emulator.log и appium.log находятся рядом с профилем.
