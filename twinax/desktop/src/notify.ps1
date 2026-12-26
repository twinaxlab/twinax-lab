# A Windows notification in the app's name (main.rs, say). Its text and the app's folder come by the environment: nothing in a
# file's name is read as a command. The name and icon are registered for this sign-in only, so an uninstall leaves nothing.
$id = 'io.github.twinaxlab.desktop'
$k = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey("Software\Classes\AppUserModelId\$id", $true, [Microsoft.Win32.RegistryOptions]::Volatile)
$k.SetValue('DisplayName', 'twinax lab'); $k.SetValue('IconUri', "$env:TWINAX_DIR\icon.png"); $k.Close()
$m = [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
$x = $m::GetTemplateContent('ToastText01')
[void]$x.GetElementsByTagName('text').Item(0).AppendChild($x.CreateTextNode($env:TWINAX_SAY))
$m::CreateToastNotifier($id).Show([Windows.UI.Notifications.ToastNotification, Windows.UI.Notifications, ContentType = WindowsRuntime]::new($x))
