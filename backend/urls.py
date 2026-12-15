"""
URL configuration for backend project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.0/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import path,include
from django.conf.urls.static import static
from django.conf import settings
from chats import links
from chats.views import chat_test_page
from rest_framework_simplejwt.views import TokenRefreshView

urlpatterns = [
    path('admin/', admin.site.urls),
    path('api/accounts/',include('accounts.urls')),
    path("api/chat/", include("chats.urls")),
    path("", links.home),
    path("api/token/refresh/", TokenRefreshView.as_view(), name="token_refresh"),

    # hiddenly.org invite links (pages + the files that let the app open them)
    path("u/", links.profile_link),
    path("invite/", links.invite_link),
    path(".well-known/apple-app-site-association", links.apple_app_site_association),
    path(".well-known/assetlinks.json", links.asset_links),
    path("links/<str:name>", links.link_asset),
]

# The old API test page, only on a development machine.
if settings.DEBUG:
    urlpatterns.append(path("chat-test/", chat_test_page))

urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)