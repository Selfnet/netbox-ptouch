from django.urls import include, path

from utilities.urls import get_model_urls

from .views import DesignView, LabelView

urlpatterns = [
    path("designs/", DesignView.as_view(), name="designs"),
    path("designs/<int:pk>/", DesignView.as_view(), name="edit_design"),
    path('labels/<str:app_label>/<str:model>/<int:pk>/', LabelView.as_view(), name='label'),
    path('label-printers/', include(get_model_urls('netbox_ptouch', 'labelprinter', detail=False))),
    path('label-printers/<int:pk>/', include(get_model_urls('netbox_ptouch', 'labelprinter'))),
]
