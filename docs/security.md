# سیاست امنیت پروژه

## وضعیت مخزن عمومی

مخزن عمومی می‌ماند تا از runner استاندارد GitHub-hosted استفاده شود. Secrets به‌صورت مقادیر ذخیره‌شده در GitHub نگهداری می‌شوند، اما عمومی بودن مخزن به معنی بی‌خطر بودن workflowهای دارای Secrets نیست.

## قوانین غیرقابل‌چشم‌پوشی

1. مقدار Secrets هرگز در کد، فایل نمونه، commit، issue، artifact، step summary یا لاگ قرار نمی‌گیرد.
2. مقدار Secrets و bearer token هرگز با `echo`, `print`, logging یا exception متن‌دار چاپ نمی‌شود.
3. workflow تست Pull Request هیچ Secret دریافت نمی‌کند.
4. workflow دارای Secrets فقط با `workflow_dispatch`، روی شاخه `main` و برای actor مالک مخزن اجرا می‌شود.
5. از `pull_request_target` و `workflow_run` برای پردازش کد غیرقابل‌اعتماد استفاده نمی‌کنیم.
6. مجوزهای `GITHUB_TOKEN` حداقلی و فقط خواندنی هستند.
7. actionهای استفاده‌شده به commit SHA ثابت و نسخه مشخص pin شده‌اند؛ checkout نیز `persist-credentials: false` دارد.
8. token دایان فقط در حافظه و هدر Authorization نگهداری می‌شود؛ در فایل یا cache قرار نمی‌گیرد.
9. خطاها فقط نوع خطا یا HTTP status عمومی را نمایش می‌دهند؛ body پاسخ، URLهای tokenدار و هدرها ثبت نمی‌شوند.
10. عملیات تغییردهنده، ایجاد بنر، انتشار و زمان‌بندی تا تصمیم جداگانه کاربر غیرفعال می‌مانند.

## نام Secrets

- `USERNAME` یا `DAYAN_USERNAME`
- `PASSWORD` یا `DAYAN_PASSWORD`

مقادیر صرفاً در job دستی smoke test به محیط Python تزریق می‌شوند.

## محدودیت اعتماد

افراد دارای دسترسی write می‌توانند کد و workflow را تغییر دهند و به همین علت باید write access به مالک مخزن و افراد کاملاً مورد اعتماد محدود بماند. هیچ PR از fork نباید به job دارای Secrets دسترسی پیدا کند.

## رسانه تلگرام

لینک مستقیم ویدئو در HTML عمومی Telegram می‌تواند URL امضاشده و موقت داشته باشد. این URL فقط برای پردازش لحظه‌ای در حافظه قابل استفاده است و نباید در فایل مخزن، لاگ، گزارش یا artifact ذخیره شود.


## پایشگر عمومی تاریخچه

Workflow `Dayan Public Feed Monitor` فقط داده عمومی کانال Telegram را می‌خواند و هیچ Secret دریافت نمی‌کند. این workflow برای ثبت snapshot فقط `contents: write` دارد و فقط فایل `data/dayan_video_snapshots.json` را به‌روزرسانی می‌کند. اجرای آن به شاخه اصلی و actor مالک محدود است.

داده‌های ذخیره‌شده شامل شناسه پست، permalink، شمارنده عمومی بازدید و نشانه‌های متنی محصول/کمپین است. هیچ ویدئو، URL امضاشده، متن کامل کپشن، نام فروشگاه یا اطلاعات حساب در فایل تاریخچه ثبت نمی‌شود.
