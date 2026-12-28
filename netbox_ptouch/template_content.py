from netbox.models import NetBoxModel
from netbox.plugins import PluginTemplateExtension


class LabelButton(PluginTemplateExtension):
    """On the page of every object"""

    def buttons(self):
        if not isinstance(self.context['object'], NetBoxModel) or not self.context['request'].user.has_perm(
                'netbox_ptouch.print_labelprinter'):
            return ''
        return self.render('netbox_ptouch/label_button.html')


template_extensions = [LabelButton]
