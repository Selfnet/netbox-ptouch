from django.urls import include, path

from utilities.urls import get_model_urls

from .views import LabelView

urlpatterns = [
    path('labels/<str:app_label>/<str:model>/<int:pk>/', LabelView.as_view(), name='label'),
    path('label-printers/', include(get_model_urls('netbox_ptouch', 'labelprinter', detail=False))),
    path('label-printers/<int:pk>/', include(get_model_urls('netbox_ptouch', 'labelprinter'))),
]
